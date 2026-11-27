"""Test whether a joint affine law can preserve genuinely coupled record state."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from platform import machine, system
from random import Random
from statistics import median
from tempfile import TemporaryDirectory

from benchmarks.compatibility.crc32c_table_proof import low_byte
from benchmarks.file_folds.derive_segment_join import verify_candidate
from benchmarks.file_folds.derive_variable_join import MASK, approve, publish
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_process import measured


CAPACITY = 1024 * 1024
INITIAL = (137, 91234)
EXCEPTION_STATE = 1431655765
EXCEPTION_BYTE = 177


def record_value(edit, record, fields, values):
    return edit.node("record_value", record=record,
                     fields=[dict(field=field, value=value) for field, value in zip(fields, values, strict=True)])


def get(edit, state, field):
    return edit.node("record_get", value=edit.read(state), field=field)


def function(edit, name, args, result, ty, *, statements=()):
    return edit.node("function", name=name, params=args, returns=ty,
                     body=edit.node("block", statements=list(statements)), result=result)


def seed(binary, graph, *, nonlinear=False, initial_values=INITIAL):
    edit = GraphEdits()
    weighted, total = [edit.node("record_field", name=name, ty="i32") for name in ("weighted", "total")]
    fields = [total, weighted]
    record = edit.node("record_type", name="Totals", fields=fields)
    ty = {"record":record}
    state = edit.node("parameter", name="state", ty=ty)
    byte, = edit.parameters(("byte",))
    factor = edit.binary("add", edit.integer(1),
                         edit.binary("logical_shift_right", edit.read(byte), edit.integer(7)))
    carried = edit.binary("multiply", get(edit, state, fields[0]), factor)
    incoming = edit.binary("add", carried, edit.read(byte))
    next_weight = edit.binary("add", get(edit, state, fields[1]), incoming)
    weight = edit.node("let", name="weighted", ty="i32", value=next_weight)
    statements = [weight]
    if nonlinear:
        left = edit.binary("equal", get(edit, state, fields[0]), edit.integer(EXCEPTION_STATE))
        right = edit.binary("equal", edit.read(byte), edit.integer(EXCEPTION_BYTE))
        condition = edit.binary("and", left, right)
        poison = edit.binary("bit_xor", edit.read(weight), edit.integer(1))
        setter = edit.node("set", binding=weight, value=poison)
        statements.append(edit.node("if", condition=condition, then_block=edit.node("block", statements=[setter]),
                                    else_block=edit.node("block", statements=[])))
    total = edit.binary("add", get(edit, state, fields[0]), edit.read(byte))
    result = record_value(edit, record, fields, (total, edit.read(weight)))
    original = function(edit, "original", [state, byte], result, ty, statements=statements)

    state = edit.node("parameter", name="state", ty=ty)
    byte, = edit.parameters(("byte",))
    call = edit.node("call", function=original, args=[edit.read(state), low_byte(edit, edit.read(byte))])
    boundary = function(edit, "update", [state, byte], call, ty)

    path, output = [edit.node("parameter", name=name, ty="path") for name in ("input", "output")]
    state = edit.node("parameter", name="state", ty=ty)
    byte, = edit.parameters(("byte",))
    update = edit.node("call", function=boundary, args=[edit.read(state), edit.read(byte)])
    initial = record_value(edit, record, fields, (edit.integer(value) for value in initial_values))
    fold = edit.node("fold_file", path=edit.read(path), initial=initial, state=state, byte=byte,
                     update=update, max_buffer_bytes=CAPACITY)
    stored = edit.node("let", name="totals", ty=ty, value=fold)
    buffer = edit.node("byte_buffer", name="report")
    encode = [stored, buffer, edit.node("append_i32", buffer=buffer, value=get(edit, stored, fields[0])),
              edit.node("append_byte", buffer=buffer, value=edit.integer(10)),
              edit.node("append_i32", buffer=buffer, value=get(edit, stored, fields[1])),
              edit.node("save_bytes", buffer=buffer, path=edit.read(output))]
    entry = function(edit, "report", [path, output], edit.integer(0), "i32", statements=encode)
    edit.node("module", name="activity", functions=[original, boundary, entry], exports=[entry, boundary])
    edit.requests.append(dict(op="set_entry", entry=entry))
    edit.node("requirement", statement="Empty input preserves both initial totals", retained=True,
              targets=[entry], inputs=["input", "output"], exit_code=0,
              files=dict(setup=dict(input=""), expect=dict(output=f"{initial_values[0]}\n{initial_values[1]}")))
    edit.commit(binary, graph)
    return dict(record=record, fields=fields, original=original, boundary=boundary, call=call)


def affine_candidate(edit, scope):
    record, fields = (scope[key] for key in ("record", "fields"))
    ty = {"record":record}
    state = edit.node("parameter", name="state", ty=ty)
    byte, = edit.parameters(("byte",))
    statements = []
    for column, values in enumerate(((0, 0), (1, 0), (0, 1))):
        seed = record_value(edit, record, fields, (edit.integer(value) for value in values))
        evaluated = edit.node("call", function=scope["original"], args=[seed, edit.read(byte)])
        statements.append(edit.node("let", name=f"basis{column}", ty=ty, value=evaluated))
    outputs = []
    for field in fields:
        offset = get(edit, statements[0], field)
        for column, source in enumerate(fields, 1):
            coefficient = edit.binary("subtract", get(edit, statements[column], field), get(edit, statements[0], field))
            contribution = edit.binary("multiply", coefficient, get(edit, state, source))
            offset = edit.binary("add", offset, contribution)
        outputs.append(offset)
    return function(edit, "recovered", [state, byte], record_value(edit, record, fields, outputs),
                    ty, statements=statements)


def reference(state, data, *, nonlinear=False):
    total, weighted = state
    for byte in data:
        exceptional = nonlinear and total == EXCEPTION_STATE and byte == EXCEPTION_BYTE
        weighted = (weighted + total * (1 + (byte >> 7)) + byte) & MASK
        total = (total + byte) & MASK
        if exceptional:
            weighted ^= 1
    return total, weighted


def verify_joins():
    rng = Random(416902)
    count = 0
    for _ in range(100):
        prefix, suffix = (rng.randbytes(rng.randrange(2049)) for _ in range(2))
        initial = rng.getrandbits(32), rng.getrandbits(32)
        before = reference(initial, prefix)
        zero = reference((0, 0), suffix)
        basis = [reference(seed, suffix) for seed in ((1, 0), (0, 1))]
        result = tuple((zero[row] + sum(before[col] * (basis[col][row] - zero[row])
                                        for col in range(2))) & MASK for row in range(2))
        assert result == reference(initial, prefix + suffix), (initial, len(prefix), len(suffix))
        count += 1
    return count


def calibrate(binary, root):
    findings = {}
    for name, nonlinear in (("coupled", False), ("nonlinear", True)):
        folder = root / name
        folder.mkdir()
        graph = folder / "totals.spg.json"
        scope = seed(binary, graph, nonlinear=nonlinear)
        git(folder, "init", "--quiet")
        approval = approve(graph)
        evidence = verify_candidate(binary, graph, approval, scope["boundary"], scope["call"],
                                    lambda edit: affine_candidate(edit, scope))
        if evidence["proof"]["status"] == "equivalent":
            assert not nonlinear
            evidence["independent_joins"] = verify_joins()
        if evidence["proof"]["status"] == "different":
            assert nonlinear
            sample, byte = evidence["proof"]["inputs"]
            state = tuple(sample["fields"][str(field)] & MASK for field in scope["fields"])
            assert (state[0], byte) == (EXCEPTION_STATE, EXCEPTION_BYTE)
            for result, changed in (("baseline_result", True), ("candidate_result", False)):
                values = evidence["proof"][result]["fields"]
                observed = tuple(values[str(field)] & MASK for field in scope["fields"])
                assert observed == reference(state, bytes([byte]), nonlinear=changed)
        findings[name] = evidence
    return findings


def kernel_study(binary, root, repetitions):
    graph = root / "totals.spg.json"
    seed(binary, graph)
    source = graph.read_bytes()
    git(root, "init", "--quiet")
    approved = approve(graph)
    publication = {name:publish(binary, graph, approved, name, lanes, revision=1, proof_field="coupled_folds")
                   for name, lanes in (("serial", 1), ("parallel", 4))}
    assert graph.read_bytes() == source
    source_path, output = root / "input", root / "output"
    large = Random(3703604).randbytes(8 * CAPACITY)
    samples = {"empty":b"", "small":bytes([0, 127, 128, 250, 255]),
               "one_lane":large[:CAPACITY // 2 - 1],
               "two_lanes":large[:CAPACITY // 2 + 1], "across_reads":large[:CAPACITY + 17], "large":large}
    grades = {}

    def observe(image, expected):
        status, resources = measured([root / image, source_path, output])
        actual = tuple(int(number) & MASK for number in output.read_text().splitlines())
        assert status == 0 and actual == expected, (image, actual, expected)
        return resources

    for name, data in samples.items():
        source_path.write_bytes(data)
        expected = reference(INITIAL, data)
        for image in publication:
            observe(image, expected)
        grades[name] = expected
    observations = {name:[] for name in publication}
    for index in range(repetitions):
        cases = tuple(observations) if index % 2 == 0 else tuple(reversed(observations))
        for image in cases:
            observations[image].append(observe(image, grades["large"]))
    return dict(platform=system(), machine=machine(), source_sha256=sha256(source).hexdigest(),
                buffer_bytes=CAPACITY, measured_bytes=len(large), publication=publication, grades=grades,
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
    with TemporaryDirectory(prefix="mizume-coupled-join-") as directory:
        root, binary = Path(directory).resolve(), args.binary.resolve()
        result = kernel_study(binary, root, args.repetitions) if args.kernel else calibrate(binary, root)
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
