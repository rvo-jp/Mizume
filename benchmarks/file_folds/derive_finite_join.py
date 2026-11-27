"""Try to derive a finite-state join for counting CSV record separators."""

import argparse
import csv
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from platform import machine, system
from statistics import median
from tempfile import TemporaryDirectory

from benchmarks.compatibility.crc32c_table_proof import low_byte
from benchmarks.file_folds.derive_coupled_join import function, get, record_value
from benchmarks.file_folds.derive_segment_join import verify_candidate
from benchmarks.file_folds.derive_variable_join import approve, publish
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_process import measured


CAPACITY = 1024 * 1024
QUOTE, NEWLINE = 34, 10
EXCEPTION_COUNT, EXCEPTION_BYTE = 1374245, 83
EMBEDDED_LIMIT = 100


def condition(edit, predicate, yes, no=()):
    return edit.node("if", condition=predicate, then_block=edit.node("block", statements=list(yes)),
                     else_block=edit.node("block", statements=list(no)))


def source_step(edit, scope, *, nonlinear, configurable, capped):
    record, fields = scope["record"], scope["fields"]
    ty = {"record":record}
    state = edit.node("parameter", name="state", ty=ty)
    byte, = edit.parameters(("byte",))
    rows = edit.node("let", name="rows", ty="i32", value=get(edit, state, fields[0]))
    quoted = edit.node("let", name="quoted", ty="bool", value=get(edit, state, fields[1]))
    statements = [rows, quoted]
    unquote = edit.node("set", binding=quoted, value=edit.node("bool", value=False))
    enquote = edit.node("set", binding=quoted, value=edit.node("bool", value=True))
    toggle = condition(edit, edit.read(quoted), [unquote], [enquote])
    add = edit.node("set", binding=rows, value=edit.binary("add", edit.read(rows), edit.integer(1)))
    inside = []
    if len(fields) == 3:
        embedded = edit.node("let", name="embedded", ty="i32", value=get(edit, state, fields[2]))
        statements.append(embedded)
        increment = edit.node("set", binding=embedded, value=edit.binary("add", edit.read(embedded), edit.integer(1)))
        if capped:
            maximum = edit.binary("equal", edit.read(embedded), edit.integer(EMBEDDED_LIMIT))
            inside.append(condition(edit, maximum, [], [increment]))
        else:
            inside.append(increment)
    add_if_outside = condition(edit, edit.read(quoted), inside, [add])
    at_newline = condition(edit, edit.binary("equal", edit.read(byte), edit.integer(NEWLINE)), [add_if_outside])
    next_state = condition(edit, edit.binary("equal", edit.read(byte), edit.integer(QUOTE)), [toggle], [at_newline])
    statements.append(next_state)
    if nonlinear or configurable:
        equals_count = edit.binary("equal", edit.read(rows), edit.integer(EXCEPTION_COUNT))
        equals_byte = edit.binary("equal", edit.read(byte), edit.integer(EXCEPTION_BYTE))
        exception = edit.binary("and", equals_count, equals_byte)
        if configurable:
            scope["control"] = edit.node("bool", value=nonlinear)
            exception = edit.binary("and", scope["control"], exception)
        force_quote = edit.node("set", binding=quoted, value=edit.node("bool", value=True))
        statements.append(condition(edit, exception, [force_quote]))
    values = [edit.read(rows), edit.read(quoted)]
    if len(fields) == 3:
        values.append(edit.read(embedded))
    result = record_value(edit, record, fields, values)
    return function(edit, "scan_byte", [state, byte], result, ty, statements=statements)


def seed(binary, graph, *, nonlinear=False, initial=0, configurable=False, embedded=False, capped=False):
    edit = GraphEdits()
    quoted = edit.node("record_field", name="quoted", ty="bool")
    count = edit.node("record_field", name="count", ty="i32")
    fields = [count, quoted]
    if embedded:
        fields.append(edit.node("record_field", name="embedded", ty="i32"))
    record = edit.node("record_type", name="CsvState", fields=fields)
    scope = dict(record=record, fields=fields)
    ty = {"record":record}
    original = source_step(edit, scope, nonlinear=nonlinear, configurable=configurable, capped=capped)
    state = edit.node("parameter", name="state", ty=ty)
    byte, = edit.parameters(("byte",))
    anchor = edit.node("call", function=original, args=[edit.read(state), low_byte(edit, edit.read(byte))])
    boundary = function(edit, "update", [state, byte], anchor, ty)
    incoming, outgoing = [edit.node("parameter", name=name, ty="path") for name in ("input", "output")]
    state = edit.node("parameter", name="state", ty=ty)
    byte, = edit.parameters(("byte",))
    update = edit.node("call", function=boundary, args=[edit.read(state), edit.read(byte)])
    initial_values = [edit.integer(initial), edit.node("bool", value=False)]
    if embedded:
        initial_values.append(edit.integer(0))
    before = record_value(edit, record, fields, initial_values)
    fold = edit.node("fold_file", path=edit.read(incoming), initial=before, state=state, byte=byte,
                     update=update, max_buffer_bytes=CAPACITY)
    report = edit.node("let", name="report", ty=ty, value=fold)
    buffer = edit.node("byte_buffer", name="output")
    count_line = edit.node("append_i32", buffer=buffer, value=get(edit, report, count))
    newline = edit.node("append_byte", buffer=buffer, value=edit.integer(NEWLINE))
    tagged = [edit.node("append_i32", buffer=buffer, value=edit.integer(flag)) for flag in (1, 0)]
    quote_flag = condition(edit, get(edit, report, quoted), tagged[:1], tagged[1:])
    statements = [report, buffer, count_line, newline, quote_flag]
    if embedded:
        statements.append(edit.node("append_byte", buffer=buffer, value=edit.integer(NEWLINE)))
        statements.append(edit.node("append_i32", buffer=buffer, value=get(edit, report, fields[2])))
    save = edit.node("save_bytes", buffer=buffer, path=edit.read(outgoing))
    entry = function(edit, "csv_rows", [incoming, outgoing], edit.integer(0), "i32",
                     statements=[*statements, save])
    edit.node("module", name="rows", functions=[original, boundary, entry], exports=[boundary, entry])
    edit.requests.append(dict(op="set_entry", entry=entry))
    edit.node("requirement", statement="Empty input preserves count and leaves no open quote", retained=True,
              targets=[entry], inputs=["input", "output"], exit_code=0,
              files=dict(setup=dict(input=""), expect=dict(output=f"{initial}\n0\n0" if embedded else f"{initial}\n0")))
    edit.commit(binary, graph)
    return dict(scope, boundary=boundary, anchor=anchor, original=original)


def candidate(edit, scope):
    record, fields = scope["record"], scope["fields"]
    ty = {"record":record}
    state = edit.node("parameter", name="state", ty=ty)
    byte, = edit.parameters(("byte",))
    before = record_value(edit, record, fields, (edit.integer(0), get(edit, state, fields[1])))
    zeroed = edit.node("call", function=scope["original"], args=[before, edit.read(byte)])
    part = edit.node("let", name="result", ty=ty, value=zeroed)
    count = edit.binary("add", get(edit, state, fields[0]), get(edit, part, fields[0]))
    result = record_value(edit, record, fields, (count, get(edit, part, fields[1])))
    return function(edit, "summary_law", [state, byte], result, ty, statements=[part])


def calibrate(binary, root):
    observations = {}
    for name, nonlinear in (("csv", False), ("counter_dependent_control", True)):
        folder = root / name
        folder.mkdir()
        graph = folder / "rows.spg.json"
        scope = seed(binary, graph, nonlinear=nonlinear)
        git(folder, "init", "--quiet")
        baseline = approve(graph)
        evidence = verify_candidate(binary, graph, baseline, scope["boundary"], scope["anchor"],
                                    lambda edit: candidate(edit, scope))
        proof = evidence["proof"]
        if nonlinear:
            assert proof["status"] == "different", evidence
            state, byte = proof["inputs"]
            assert state["fields"][str(scope["fields"][0])] == EXCEPTION_COUNT and byte == EXCEPTION_BYTE, proof
        else:
            assert proof["status"] == "equivalent", evidence
        observations[name] = evidence
    return observations


def fixtures():
    row = b'1,"escaped ""value""\nand a comma,",last\r\n'
    prefix = b'1,"'
    boundary = CAPACITY // 4
    escaped_split = prefix + b"x" * (boundary - len(prefix) - 1) + b'""inside\ncontinued",z\r\n'
    lead, end = b"0,", b",tail\r\n"
    fixed_size = len(lead) + len(end)
    escaped_split += lead + b"y" * (CAPACITY - len(escaped_split) - fixed_size) + end
    large_count = (8 * CAPACITY - fixed_size) // len(row)
    large = row * large_count
    large += lead + b"z" * (8 * CAPACITY - len(large) - fixed_size) + end
    return {"empty":b"", "quoted_newline":row, "escaped_quote_split":escaped_split,
            "cross_input_buffer":escaped_split + row * 7, "large":large}


def kernel_study(binary, root, repetitions):
    graph = root / "rows.spg.json"
    seed(binary, graph)
    source = graph.read_bytes()
    git(root, "init", "--quiet")
    approved = approve(graph)
    publication = {name:publish(binary, graph, approved, name, lanes, revision=1, proof_field="finite_folds")
                   for name, lanes in (("serial", 1), ("parallel", 4))}
    assert graph.read_bytes() == source
    incoming, outgoing = root / "csv", root / "rows"

    def observe(image, expected):
        status, usage = measured([root / image, incoming, outgoing])
        actual = tuple(map(int, outgoing.read_text().splitlines()))
        assert status == 0 and actual == expected, (image, actual, expected)
        return usage

    grades = {}
    for name, data in fixtures().items():
        previous = csv.field_size_limit(max(csv.field_size_limit(), len(data)))
        try:
            reader = csv.reader(StringIO(data.decode("ascii"), newline=""), strict=True)
            rows = 0
            for row in reader:
                assert len(row) == 3, (name, len(row))
                rows += 1
            expected = (rows, 0)
        finally:
            csv.field_size_limit(previous)
        incoming.write_bytes(data)
        for image in publication:
            observe(image, expected)
        grades[name] = dict(bytes=len(data), rows=expected[0], open_quote=expected[1])
    observations = {name:[] for name in publication}
    for index in range(repetitions):
        order = tuple(observations) if index % 2 == 0 else tuple(reversed(observations))
        for image in order:
            expected = (grades["large"]["rows"], grades["large"]["open_quote"])
            observations[image].append(observe(image, expected))
    return dict(platform=system(), machine=machine(), source_sha256=sha256(source).hexdigest(),
                buffer_bytes=CAPACITY, publication=publication, independent=grades,
                medians_ms={name:median(row["wall_ns"] for row in values) / 1e6 for name, values in observations.items()},
                observations=observations)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--kernel", action="store_true")
    parser.add_argument("--repetitions", type=int, default=12)
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("repetitions must be positive")
    with TemporaryDirectory(prefix="mizume-finite-join-") as directory:
        root, binary = Path(directory).resolve(), args.binary.resolve()
        result = kernel_study(binary, root, args.repetitions) if args.kernel else calibrate(binary, root)
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
