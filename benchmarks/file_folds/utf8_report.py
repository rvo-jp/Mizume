"""Construct a bounded UTF-8 file report from the RFC's scalar byte sequences."""

from argparse import ArgumentParser
from collections import deque
from dataclasses import replace
from itertools import product
import json
import os
from pathlib import Path
import platform
from random import Random
from statistics import median
from subprocess import run
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

from benchmarks.file_folds.derive_coupled_join import function, get, record_value
from benchmarks.file_folds.derive_finite_join import condition
from benchmarks.native.native_process import measured
from benchmarks.support import GraphEdits, call, commit, git

from .utf8_local import derive, emit_header, prove

WINDOW = 4 * 1024**2
LIMIT = 128 * 1024**2
CONTINUATION = (0x80, 0xBF)
# Each production supplies its UTF-16 width on completion. The byte languages
# are disjoint at emission and no complete code point is a prefix of another.
PRODUCTIONS = (
    (((0x00, 0x7F),), 1),
    (((0xC2, 0xDF), CONTINUATION), 1),
    (((0xE0, 0xE0), (0xA0, 0xBF), CONTINUATION), 1),
    (((0xE1, 0xEC), CONTINUATION, CONTINUATION), 1),
    (((0xED, 0xED), (0x80, 0x9F), CONTINUATION), 1),
    (((0xEE, 0xEF), CONTINUATION, CONTINUATION), 1),
    (((0xF0, 0xF0), (0x90, 0xBF), CONTINUATION, CONTINUATION), 2),
    (((0xF1, 0xF3), CONTINUATION, CONTINUATION, CONTINUATION), 2),
    (((0xF4, 0xF4), (0x80, 0x8F), CONTINUATION, CONTINUATION), 2),
)


def octet_rules(productions):
    """Create deterministic transitions of incomplete productions and their weights."""
    root = tuple(sorted(set(productions)))
    if not root or any(not parts or size not in (1, 2) for parts, size in root):
        raise ValueError("expected nonempty byte productions with a UTF-16 width")
    if any(not 0 <= low <= high <= 255 for parts, _ in root for low, high in parts):
        raise ValueError("a production contains an invalid byte range")
    queue = deque([root])
    number = {root: 0}
    table = []
    while queue:
        tails = queue.popleft()
        row = []
        for octet in range(256):
            endings, pending = set(), set()
            for ((low, high), *part), size in tails:
                if low <= octet <= high:
                    if part:
                        pending.add((tuple(part), size))
                    else:
                        endings.add(size)
            if len(endings) > 1 or (endings and pending):
                raise ValueError("byte productions do not define one unambiguous code point")
            if endings:
                row.append(endings.pop())
            elif not pending:
                row.append(-1)
            else:
                state = tuple(sorted(pending))
                if state not in number:
                    number[state] = len(number)
                    queue.append(state)
                row.append(number[state] << 2)
        table.append(row)
    return table


def construct(binary, graph):
    e = GraphEdits()

    def create(kind, name, ty, **rest):
        return e.node(kind, name=name, ty=ty, **rest)

    def literal(item):
        return e.node("bool", value=item) if isinstance(item, bool) else e.integer(item)

    def record(name, defaults):
        fields = {label: create("record_field", label, "bool" if isinstance(default, bool) else "i32")
                  for label, default in defaults.items()}
        record = e.node("record_type", name=name, fields=list(fields.values()))
        return record, fields, dict(record=record)

    def local(name, value, ty="i32"):
        return create("let", name, ty, value=value)

    def assign(place, value):
        return e.node("set", binding=place, value=value)

    def invoke(target, *args):
        return e.node("call", function=target, args=list(args))

    def advance(place, by):
        return assign(place, e.binary("add", e.read(place), by))

    def equals(place, value):
        return e.binary("equal", e.read(place), literal(value))

    beginning = dict(mode=0, offset=0, start=0, invalid=-1, points=0, units=0)
    work, slots, state_type = record("DecodeState", beginning)
    defaults = dict(reportable=True, valid=False, points=-1, units=-1, error_at=-1)
    result, columns, report_type = record("Utf8Report", defaults)
    state = create("parameter", "state", state_type)
    byte = create("parameter", "octet", "i32")
    current = {name: local(name, get(e, state, field)) for name, field in slots.items()}
    mode, offset, start, invalid, points, units = current.values()
    action = local("action", literal(-1))
    table = octet_rules(PRODUCTIONS)
    tables = [e.node("i32_table", index=e.read(byte), values=row, default=-1) for row in table]
    transitions = [condition(e, equals(mode, index), [assign(action, item)])
                   for index, item in enumerate(tables)]
    width = local("utf16_width", e.binary("logical_shift_right", e.binary(
        "multiply", e.read(action), literal(1 << 30)), literal(30)))
    become = assign(mode, e.binary("logical_shift_right", e.read(action), literal(2)))
    found = condition(e, e.binary("less_than", literal(0), e.read(width)),
                      [advance(points, literal(1)), advance(units, e.read(width))])
    failed = condition(e, e.binary("less_than", e.read(action), literal(0)),
        [assign(mode, literal(-1)), assign(invalid, e.read(offset))], [width, become, found])
    advance_state = condition(e, e.binary("less_than", literal(-1), e.read(mode)),
        [condition(e, equals(mode, 0), [assign(start, e.read(offset))]), *transitions, failed])
    update = function(e, "octet", [state, byte], record_value(
        e, work, slots.values(), [e.read(value) for value in current.values()]), state_type,
        statements=[*current.values(), action, advance_state, advance(offset, literal(1))])
    seed = function(e, "initial", [], record_value(
        e, work, slots.values(), [literal(value) for value in beginning.values()]), state_type)

    state = create("parameter", "state", state_type)
    values = {name: local(name, literal(value), "bool" if isinstance(value, bool) else "i32")
              for name, value in defaults.items()}
    start_to_bad = literal(False)
    complete = e.binary("equal", get(e, state, slots["mode"]), literal(0))
    closed = [assign(values["valid"], literal(True)),
              *(assign(values[name], get(e, state, slots[name])) for name in ("points", "units"))]
    invalid_octet = e.binary("less_than", get(e, state, slots["mode"]), literal(0))
    choose_bad = e.binary("and", start_to_bad, invalid_octet)
    error = condition(e, choose_bad, [assign(values["error_at"], get(e, state, slots["invalid"]))],
                      [assign(values["error_at"], get(e, state, slots["start"]))])
    finish = function(e, "finalize", [state], record_value(
        e, result, columns.values(), [e.read(binding) for binding in values.values()]), report_type,
        statements=[*values.values(), condition(e, complete, closed, [error])])

    prior = create("parameter", "state", state_type)
    view = create("parameter", "bytes", "byte_view")
    fold = function(e, "walk", [prior, view], e.node("hole", ty=state_type), state_type)
    data = create("parameter", "bytes", "byte_view")
    report = function(e, "describe_utf8", [data], invoke(finish, invoke(fold, invoke(seed), e.read(data))), report_type)
    origin = create("parameter", "input", "path")
    target = create("parameter", "output", "path")
    entry = function(e, "inspect_utf8", [origin,target], e.node("hole", ty="i32"), "i32")
    e.node("module", name="unicode", functions=[update, seed, finish, fold, report, entry], exports=[report, entry])
    e.requests.append(dict(op="set_entry", entry=entry))
    delivery = e.node("requirement", statement="Derive file observations from the approved UTF-8 report",
        retained=True, targets=[entry], delegation=dict(function=report, max_buffer_bytes=WINDOW,
            output=dict(accept=columns["reportable"], fields=[columns[name] for name in ("points", "units", "error_at")])))
    e.node("requirement", statement="Only read the given file and write the output report", retained=True, targets=[entry],
           file_read_limits=[dict(parameter=origin, max_bytes=LIMIT)],
           allowed_file_effects=[dict(effect="read", parameter=origin), dict(effect="write", parameter=target)])
    e.node("requirement", statement="A supplementary character needs one point and two UTF-16 units", retained=True,
           targets=[entry], exit_code=0, inputs=["input", "output"], files=dict(
               setup=dict(input="a💡"), expect=dict(output="2\n3\n-1\n")))
    e.requests.extend((dict(op="implement_byte_fold", function=fold, update=update),
                       dict(op="implement_delegation", requirement=delivery)))
    e.commit(binary, graph)
    return report, columns, start_to_bad, tables[0], dict(modes=len(table), emitted_edits=len(e.requests) - 1)


def reference(blob, offending_byte):
    try:
        text = blob.decode("utf-8")
    except UnicodeDecodeError as error:
        position = error.end if offending_byte and error.reason == "invalid continuation byte" else error.start
        return -1, -1, position
    return len(text), len(text.encode("utf-16-le")) // 2, -1


def fixtures():
    yield b""
    yield from (bytes([value]) for value in range(256))
    special = (0, 0x7F, 0x80, 0x8F, 0x90, 0x9F, 0xA0, 0xBF, 0xC0, 0xC2, 0xDF, 0xE0, 0xED, 0xF0, 0xF4, 0xF5, 0xFF)
    yield from (bytes(chars) for chars in product(special, repeat=2))
    random = Random(241344)
    for _ in range(180):
        prefix = ''.join(chr(random.choice((random.randrange(0x80), random.randrange(0x800, 0xD800),
                                           random.randrange(0x10000, 0x110000)))) for _ in range(random.randrange(1,10)))
        source = prefix.encode("utf-8")
        yield source
        tail = bytes(random.randrange(256) for _ in range(random.randrange(1,5)))
        yield source + tail
    for width in (WINDOW // 4, WINDOW, WINDOW - 3):
        for size in (1,2,3):
            prefix = b'a' * (width - size)
            yield prefix + "💡z".encode("utf-8") + b"z" * WINDOW
            yield prefix + b"\xf0\x9f\x92a" + b"z" * WINDOW
    for width in range(WINDOW // 4 - 4, WINDOW // 4 + 4):
        prefix = b"a" * (width - 1)
        yield prefix + "💡z".encode() + b"z" * WINDOW
        yield prefix + b"\xf0\x9f\x92a" + b"z" * WINDOW
    yield b"ASCII" * 32 + b"\xf4\x8f\xbf"


def command(executable, data, report):
    if isinstance(executable, Path):
        return [executable, data, report]
    return [*executable, data, report]


def inspect(executable, root, blob):
    data, report = root / "input", root / "output"
    data.write_bytes(blob)
    response = run(command(executable, data, report), capture_output=True, timeout=15)
    assert response.returncode == 0, response
    return tuple(map(int, report.read_text().splitlines()))


def publish(binary, graph, name, lanes, revision, edits=()):
    reply, payload = call(binary, graph, "deliver", dict(
        revision=revision, edits=list(edits), fold_parallel_lanes=lanes, output=name))
    assert not reply["isError"], payload
    if lanes == 4:
        assert payload["fold_parallel"]["copy_folds"] == 1, payload
    return Path(payload["artifact"]["output"]), payload


def compile_local(graph, initial_table, root):
    nodes = json.loads(graph.read_bytes())["nodes"]
    tables = [(int(id), node) for id, node in nodes.items() if node["kind"] == "i32_table"]
    tables.sort()
    assert tables[0][0] == initial_table and all(node["default"] == -1 for _, node in tables)
    table = [node["values"] for _, node in tables]
    local = derive(table)
    evidence = prove(table, local)
    failures = {}
    faults = (("missing_width", replace(local, extra_width=0)),
              ("missing_range", replace(local, restrictions=local.restrictions[1:])))
    for name, candidate in faults:
        try:
            prove(table, candidate)
        except ValueError as error:
            failures[name] = str(error)
        else:
            raise AssertionError(f"the local proof accepted {name}")
    emit_header(root / "local_table.h", table, local, evidence)
    binary = root / "local"
    runtime = Path(__file__).with_name("utf8_local_runtime.c")
    run(["clang", "-std=c17", "-O3", "-Wall", "-Wextra", "-Werror", "-pthread", "-I", root,
         runtime, "-o", binary], check=True)
    return binary, {k: v for k, v in evidence.items() if isinstance(v, int)} | {"rejected_plans": failures}


def preserve_fields(target, columns, baseline):
    return [dict(op="insert", node=dict(kind="requirement", statement=f"Keep {field}", retained=True,
                 targets=[target], preserve_result_from=dict(commit=baseline, field=columns[field])))
            for field in ("valid", "points", "units")]


def compare_proofs(binary, prior, root, trials):
    graph = root / "utf8.spg.json"
    target, columns, rule, _, _ = construct(binary, graph)
    git(root, "init", "--quiet")
    baseline = commit(root, "Approve the RFC UTF-8 report")
    keep = preserve_fields(target, columns, baseline)
    programs = {"individual": prior, "shared": binary}
    timings = {method: {key: [] for key in programs} for method in ("verify", "deliver")}
    rng = Random(7390)
    with patch.dict(os.environ, {"MIZUME_Z3": str(root / "no-z3")}):
        edits = [*keep, dict(op="replace", id=rule, node=dict(kind="bool", value=True))]
        _, approved = publish(binary, graph, "approved", 4, 1, edits)
        assert len(approved["verified_result_equivalence"]) == 3, approved
        exact = graph.read_bytes()
        for tool, args in (
            ("verify", dict(strict=True)),
            ("deliver", dict(revision=2, output="candidate", edits=[], dry_run=True, fold_parallel_lanes=4)),
        ):
            expected = None
            for _ in range(trials):
                order = list(programs)
                rng.shuffle(order)
                for name in order:
                    started = perf_counter()
                    reply, found = call(programs[name], graph, tool, args)
                    timings[tool][name].append(perf_counter() - started)
                    assert not reply["isError"], found
                    assert graph.read_bytes() == exact
                    assert sorted(found["verified_result_equivalence"]) == sorted(
                        approved["verified_result_equivalence"]), found
                    if tool == "deliver":
                        artifact = found["artifact"]["sha256"]
                        if expected is None:
                            expected = artifact
                        assert artifact == expected, found
    return dict(host=platform.platform(), trials=trials, approved_fields=len(keep),
                methods={tool: {name: dict(samples=values, median_seconds=median(values))
                                for name, values in results.items()} for tool, results in timings.items()})


def study(binary, root, compare, previous=None, controls=None, trials=7, generate_local=False):
    graph = root / "utf8.spg.json"
    target, columns, rule, initial_table, assembly = construct(binary, graph)
    git(root, "init", "--quiet")
    baseline = commit(root, "Approve the RFC UTF-8 report")
    proof = preserve_fields(target, columns, baseline)
    executable = {}
    with patch.dict(os.environ, {"MIZUME_Z3": str(root / "no-z3")}):
        if previous:
            executable["previous_parallel"], _ = publish(previous, graph, "old", 4, 1)
        for which, lanes in (("serial", 1), ("parallel", 4)):
            executable[which], _ = publish(binary, graph, which, lanes, 1)
        change = dict(op="replace", id=rule, node=dict(kind="bool", value=True))
        executable["changed"], receipt = publish(binary, graph, "changed", 4, 1, [*proof, change])
        assert len(receipt["verified_result_equivalence"]) == len(proof), receipt
        snapshot = graph.read_bytes()
        table = json.loads(snapshot)["nodes"][str(initial_table)]
        table["values"][ord("M")] = -1
        reply, refused = call(binary, graph, "deliver", dict(revision=2, output="bad", edits=[
            dict(op="replace", id=initial_table, node=table)]))
        assert reply["isError"], refused
        assert graph.read_bytes() == snapshot and not (root / "bad").exists()
        violation = next(issue["result_equivalence"] for issue in refused["diagnostics"]
                         if issue["code"] == "result_equivalence_failed"
                         and issue["result_equivalence"]["field"] == columns["valid"])
        assert violation["inputs"] == [[ord("M")]]
    if generate_local:
        generated, certificate = compile_local(graph, initial_table, root)
        assembly["local_certificate"] = certificate
        executable["local_serial"] = (generated, "start", "1")
        executable["local_parallel"] = (generated, "start", "4")
        executable["local_offending"] = (generated, "offending", "4")
    compared = 0
    if compare:
        for blob in fixtures():
            for name, native in (executable | (controls or {})).items():
                expected = reference(blob, name in ("changed", "local_offending"))
                observed = inspect(native, root, blob)
                assert observed == expected, (name, blob[:40], expected, observed)
                compared += 1
        data, output = root / "input", root / "output"
        with data.open("wb") as file:
            file.truncate(LIMIT + 1)
        for native in (executable | (controls or {})).values():
            output.write_bytes(b"keep")
            refused = run(command(native, data, output), capture_output=True, timeout=15)
            assert refused.returncode == 65 and output.read_bytes() == b"keep", refused
        assembly["oversize_cases"] = len(executable | (controls or {}))
    example = b"prefix\xf0\x9f\x92x"
    original = inspect(executable["parallel"], root, example)
    modified = inspect(executable["changed"], root, example)
    assert original == reference(example, False) and modified == reference(example, True) and original != modified
    verified = assembly | dict(checked=compared, retained_proofs=len(proof), example=example.hex(),
                           original=original, modified=modified, rejected=violation)
    if controls:
        tools = {name: native for name, native in executable.items() if name not in ("changed", "local_offending")} | controls
        verified["performance"] = timing(tools, root, trials)
    return verified


def timing(tools, root, trials):
    sources = {
        "ascii": (b"line with only ascii values\n" * 256, b""),
        "ascii_mixed": ((b"local path of valid bytes\n" * 40) + "é 東京 💡\n".encode(), b""),
        "multibyte": ("é東京💡â日😀".encode() * 32, b""),
        "bad_tail": ((b"streamed record\n" * 73) + "漢字💡".encode(), b"\xf0\x9f\x92x"),
    }
    random = Random(192544)
    evidence = {}
    data, out = root / "input", root / "output"
    for name, (chunk, tail) in sources.items():
        blob = chunk * ((48 * 1024**2) // len(chunk)) + tail
        expected = reference(blob, False)
        for tool, path in tools.items():
            assert inspect(path, root, blob) == expected, (name, tool, expected)
        del blob
        seen = {tool: [] for tool in tools}
        for _ in range(trials):
            order = list(tools)
            random.shuffle(order)
            for tool in order:
                status, usage = measured(command(tools[tool], data, out), cwd=root)
                assert status == 0 and tuple(map(int, out.read_text().splitlines())) == expected, (name, tool)
                seen[tool].append(usage)
        evidence[name] = dict(bytes=data.stat().st_size, expected=expected, measurements={
            name: dict(median_seconds=median(row["wall_ns"] for row in samples) / 1e9,
                       peak_rss_bytes=max(row["max_rss_bytes"] for row in samples), samples=samples)
            for name, samples in seen.items()})
    return dict(trials=trials, host=platform.platform(), inputs=evidence)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("mizume", type=Path)
    parser.add_argument("--fixtures", action="store_true")
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--cpp", type=Path)
    parser.add_argument("--rust", type=Path)
    parser.add_argument("--local", action="store_true")
    parser.add_argument("--proof-comparison", type=Path)
    parser.add_argument("--trials", type=int, default=7)
    args = parser.parse_args()
    if args.trials <= 0:
        parser.error("trials must be positive")
    previous = args.previous.resolve() if args.previous else None
    controls = {name: path.resolve() for name, path in (("cpp", args.cpp), ("rust", args.rust)) if path}
    with TemporaryDirectory(prefix="mizume-utf8-") as path:
        if args.proof_comparison:
            result = compare_proofs(args.mizume.resolve(), args.proof_comparison.resolve(), Path(path), args.trials)
        else:
            result = study(args.mizume.resolve(), Path(path), args.fixtures, previous, controls, args.trials, args.local)
        print(json.dumps(result, indent=2))
