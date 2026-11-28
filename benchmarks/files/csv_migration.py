"""Derive a byte-stream CSV dialect migration and prove preserved field data."""

from argparse import ArgumentParser
from ctypes import CDLL, c_int32
from hashlib import sha256
from itertools import groupby
import csv
import io
import json
from pathlib import Path
from platform import machine, system
from random import Random
from shutil import copyfile
from statistics import median
from subprocess import run
from tarfile import open as archive_open
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from benchmarks.file_folds.derive_coupled_join import function
from benchmarks.file_folds.derive_finite_join import condition
from benchmarks.files.regular_domain import Domain, equivalent_on, guarded, language_marker
from benchmarks.files.stream_transducer import (
    Transducer, Transition, build, compose, native_program, output_bound,
)
from benchmarks.native.native_format import library_name
from benchmarks.support import ROOT, GraphEdits, call


START, FIELD, BARE, QUOTED, AFTER_QUOTE, CR, BAD = range(7)
QUOTE = ord('"')
COMMA, SEMICOLON = ord(","), ord(";")
LF, RETURN = 10, 13
END_FIELD, END_ROW = 254, 255
PRINTABLE = range(32, 127)
END = -1
FINAL_STATES = (True, True, True, False, True, False, False)


def decode_action(state, byte, delimiter):
    """Return a state and field-data events for the declared CSV dialect."""
    if byte == END:
        return (state, (END_ROW,)) if FINAL_STATES[state] and state != START else (state, ())
    if state == BAD:
        return BAD, ()
    if state == CR:
        return (START, (END_ROW,)) if byte == LF else (BAD, ())
    if state == QUOTED:
        if byte == QUOTE:
            return AFTER_QUOTE, ()
        if byte in PRINTABLE or byte in (LF, RETURN):
            return QUOTED, (None,)
        return BAD, ()
    if state == AFTER_QUOTE and byte == QUOTE:
        return QUOTED, (QUOTE,)
    if byte == delimiter:
        return FIELD, (END_FIELD,)
    if byte in (LF, RETURN):
        if state == START:
            return BAD, ()
        return (START, (END_ROW,)) if byte == LF else (CR, ())
    if byte == QUOTE:
        return (QUOTED, ()) if state in (START, FIELD) else (BAD, ())
    if state != AFTER_QUOTE and byte in PRINTABLE:
        return BARE, (None,)
    return BAD, ()


def encode_action(state, byte, delimiter):
    """Quote each field, use a single LF to delimit each record."""
    if byte == END:
        return state, ()
    if byte in (END_FIELD, END_ROW):
        terminator = delimiter if byte == END_FIELD else LF
        return 0, (QUOTE, terminator) if state else (QUOTE, QUOTE, terminator)
    payload = (QUOTE, QUOTE) if byte == QUOTE else (None,)
    return 1, payload if state else (QUOTE, *payload)


def table(action, states):
    def evaluate(state, byte):
        target, output = action(state, byte)
        return Transition(target, bytes(byte if value is None else value for value in output))

    return Transducer(tuple(tuple(evaluate(state, byte) for byte in range(256))
                            for state in range(states)),
                      tuple(evaluate(state, END).output for state in range(states)))


def native_transitions(binary, root, name, action, states):
    edits = GraphEdits()
    state, byte = edits.parameters(("state", "byte"))
    value = edits.node("let", name="transition", ty="i32", value=edits.integer(0))

    def assign(action_value):
        target, output = action_value
        base = (target << 26) | (len(output) << 24)
        for index, datum in enumerate(output):
            if datum is not None:
                base |= datum << (index * 8)
        result = edits.integer(base)
        for index, datum in enumerate(output):
            if datum is None:
                variable = edits.read(byte)
                if index:
                    variable = edits.binary("multiply", variable, edits.integer(1 << (index * 8)))
                result = edits.binary("add", result, variable)
        return edits.node("set", binding=value, value=result)

    def selects(binding, first, last):
        operand = edits.read(binding)
        if first == last:
            return edits.binary("equal", operand, edits.integer(first))
        minimum = edits.binary("less_than", edits.integer(first - 1), operand)
        maximum = edits.binary("less_than", edits.read(binding), edits.integer(last + 1))
        return edits.binary("and", minimum, maximum)

    clauses = []
    for index in range(states):
        paths = []
        for effect, group in groupby(range(-1, 256), key=lambda raw: action(index, raw)):
            selected = list(group)
            yes = assign(effect)
            goal = selects(byte, selected[0], selected[-1])
            paths.append(condition(edits, goal, [yes]))
        clauses.append(condition(edits, selects(state, index, index), paths))
    target = function(edits, name, [state, byte], edits.read(value), "i32",
                      statements=[value, *clauses])
    edits.node("module", name="migration", functions=[target], exports=[target])
    edits.node("c_export", symbol="transition", function=target, arity=2)
    graph = root / (name + ".spg.json")
    edits.commit(binary, graph)
    artifact = library_name(name)
    receipt, status = call(binary, graph, "build", dict(output=artifact, artifact="dylib"))
    if receipt["isError"]:
        raise ValueError(status)
    library = CDLL(str(root / artifact))
    native = library.transition
    native.argtypes = (c_int32, c_int32)
    native.restype = c_int32

    def observed(current, raw):
        bits = native(current, raw)
        target = bits >> 26
        assert 0 <= target < states
        count = bits >> 24 & 3
        return Transition(target, (bits & 0xFFFFFF).to_bytes(count, "little"))

    found = Transducer(tuple(tuple(observed(current, raw) for raw in range(256))
                             for current in range(states)),
                       tuple(observed(current, END).output for current in range(states)))
    assert found == table(action, states)
    return found


def language(decoder):
    return Domain(tuple(tuple(-1 if item.state == BAD else item.state for item in row)
                        for row in decoder.rows), FINAL_STATES)


def record_events(rows):
    encoded = bytearray()
    for row in rows:
        for index, field in enumerate(row):
            encoded.extend(field.encode("ascii"))
            encoded.append(END_ROW if index == len(row) - 1 else END_FIELD)
    return bytes(encoded)


def independent(data, delimiter):
    source = io.StringIO(data.decode("ascii"), newline="")
    return record_events(csv.reader(source, delimiter=chr(delimiter), strict=True))


def valid_data():
    yield b""
    yield b'""'
    yield b','
    yield b'"a;","line\r\nnext","a""b"\r\n'
    yield b'a,b\r\n,,""\na,"b\nc"'
    for width in (32764, 32765, 32766, 32767, 32768, 32769):
        yield b'"' + b'a' * width + b'""\r\nnext",x\r\n'
    random = Random(0x436F6E7472616374)
    alphabet = "ab c,;\"\r\n"
    for _ in range(160):
        rows = [["".join(random.choices(alphabet, k=random.randrange(10)))
                 for _ in range(random.randrange(1, 6))] for _ in range(random.randrange(1, 12))]
        output = io.StringIO(newline="")
        writer = csv.writer(output, lineterminator="\r\n")
        writer.writerows(rows)
        yield output.getvalue().encode("ascii")


def verify_native(program, root, rows, decoder, migrated, scope):
    incoming, outgoing = root / "before.csv", root / "after.csv"
    for data in rows:
        assert scope.accepts(data), data[:30]
        before = independent(data, COMMA)
        assert decoder.observe(data) == before
        incoming.write_bytes(data)
        run([program, incoming, outgoing], capture_output=True, check=True, timeout=10)
        after = outgoing.read_bytes()
        assert after == migrated.observe(data)
        assert independent(after, SEMICOLON) == before
    invalid = [b'\n', b'a"b', b'"unfinished', b'a\r', b'a\rX', b'\x00', b'a,"b"x']
    for data in invalid:
        assert not scope.accepts(data)
        incoming.write_bytes(data)
        outgoing.write_bytes(b"previous output")
        process = run([program, incoming, outgoing], capture_output=True, timeout=10)
        assert process.returncode == 65, (data, process)
        assert outgoing.read_bytes() == b"previous output"
        assert not list(root.glob(".mizume-stream.*"))
    return len(rows), len(invalid)


def study(binary, root, controls=None, repetitions=0):
    old = native_transitions(binary, root, "csv_comma", lambda s, b: decode_action(s, b, COMMA), 7)
    new = native_transitions(binary, root, "csv_semicolon", lambda s, b: decode_action(s, b, SEMICOLON), 7)
    encoder = native_transitions(binary, root, "encode_semicolon", lambda s, b: encode_action(s, b, SEMICOLON), 2)
    translate = compose(old, encoder)
    accepted = language(old)
    global_newlines = build(binary, root, "newline")
    wrong = equivalent_on(old, compose(global_newlines, old), accepted)
    assert wrong == dict(status="different", input=[QUOTE, RETURN, LF, QUOTE])
    correct = equivalent_on(old, compose(translate, new), accepted)
    assert correct["status"] == "equivalent"
    accept = Transducer(((Transition(0, b""),) * 256,), (b"\x01",))
    output_is_valid = equivalent_on(accept, compose(translate, language_marker(language(new))), accepted)
    assert output_is_valid["status"] == "equivalent"
    wrong_target = equivalent_on(accept, compose(translate, language_marker(accepted)), accepted)
    assert wrong_target == dict(status="different", input=[COMMA])
    drift = equivalent_on(old, compose(translate, old), accepted)
    assert drift == dict(status="different", input=[COMMA])
    bad_encoder = table(lambda s, b: encode_action(s, b, COMMA), 2)
    wrong_delimiter = equivalent_on(old, compose(compose(old, bad_encoder), new), accepted)
    assert wrong_delimiter == dict(status="different", input=[COMMA])

    guarded_translate, final = guarded(translate, accepted)
    limit = 64 * 1024 * 1024
    bound = output_bound(guarded_translate, limit)[0]
    executable = native_program(root, "migrate-csv", guarded_translate, max_input=limit,
                                max_output=bound, accepted=final)
    saved = list(valid_data())
    valid, invalid = verify_native(executable, root, saved, old, translate, accepted)
    candidates = [("cpp", controls / "cpp-control"), ("rust", controls / "rust-control")] if controls else []
    observations = {name: verify_control(path, saved, translate) for name, path in candidates}
    performance = {}
    if repetitions:
        data_dir = controls / "csv-1.4.0/examples/data/bench"
        for filename in ("gtfs-mbta-stop-times.csv", "game.csv"):
            performance[filename] = measure(root, executable, candidates, data_dir / filename,
                                            accepted, repetitions)
    return dict(host=f"{system()}-{machine()}",
                global_newline_counterexample=wrong, wrong_delimiter_counterexample=wrong_delimiter,
                old_consumer_counterexample=drift, exact_migration=correct,
                input_limit=limit, output_limit=bound, valid_cases=valid, invalid_cases=invalid,
                runtime_states=len(guarded_translate.rows),
                target_acceptance=output_is_valid, source_controls=observations, performance=performance)


UPSTREAM = {
    "csv.hpp": "fe1ba29657e6db9968889738cb73c6643a0eda5992f54e9a228d86f5344b79e7",
    "csv-1.4.0.crate": "52cd9d68cf7efc6ddfaaee42e7288d3a99d613d4b50f76ce9827ae0c6e14f938",
    "csv-core-0.1.13.crate": "704a3c26996a80471189265814dbc2c257598b96b8a7feae2d31ace646bb9782",
}


def compile_controls(inputs, root):
    for name, expected in UPSTREAM.items():
        source = inputs / name
        assert sha256(source.read_bytes()).hexdigest() == expected, source
        if name.endswith(".crate"):
            with archive_open(source, "r:gz") as archive:
                archive.extractall(root, filter="data")
    source = Path(__file__)
    run(["clang++", "-std=c++20", "-O3", "-I", inputs, source.with_name("csv_migration_control.cpp"),
         "-o", root / "cpp-control"], check=True, timeout=45)
    cargo = root / "rust"
    (cargo / "src").mkdir(parents=True)
    copyfile(source.with_name("csv_migration_control.rs"), cargo / "src/main.rs")
    (cargo / "Cargo.toml").write_text(
        '[package]\nname = "csv-contract"\nversion = "0.0.0"\nedition = "2024"\n'
        '[dependencies]\ncsv = {path = "../csv-1.4.0"}\n'
        '[patch.crates-io]\ncsv-core = {path = "../csv-core-0.1.13"}\n'
    )
    run(["cargo", "build", "--offline", "--release"], cwd=cargo, check=True, timeout=60)
    rust = cargo / "target/release/csv-contract"
    rust.rename(root / "rust-control")


def verify_control(program, cases, translate):
    def use(data, delimiter, mode="read"):
        return run([program, chr(delimiter), mode], input=data, capture_output=True,
                   check=True, timeout=30).stdout

    equal_output = 0
    for data in cases:
        expected = independent(data, COMMA)
        assert use(data, COMMA) == expected, (program, data[:50])
        after = translate.observe(data)
        assert use(after, SEMICOLON) == expected, (program, after[:50])
        control = use(data, COMMA, "write")
        assert independent(control, SEMICOLON) == expected, (program, control[:50])
        equal_output += control == after
    return dict(verified_before=len(cases), verified_after=len(cases),
                verified_source_migration=len(cases), byte_identical_output=equal_output)


def measure(root, executable, controls, data, scope, repetitions):
    raw = data.read_bytes()
    assert raw.endswith(b"\n") and scope.accepts(raw)
    copies = (32 * 1024 * 1024) // len(raw)
    payload = raw * copies
    source = root / "workload.csv"
    source.write_bytes(payload)
    observed = {}
    arms = [("mizume", executable), *controls]
    for trial in range(repetitions):
        for offset in range(len(arms)):
            name, binary = arms[(trial + offset) % len(arms)]
            destination = root / ("workload-" + name + ".csv")
            started = perf_counter_ns()
            if name == "mizume":
                run([binary, source, destination], capture_output=True, check=True, timeout=30)
            else:
                pending = root / (destination.name + ".pending")
                with source.open("rb") as input_file, pending.open("wb") as output_file:
                    command = [binary, ",", "write"]
                    if name == "cpp":
                        command.append(source)
                    run(command, stdin=input_file, stdout=output_file, check=True, timeout=30)
                pending.replace(destination)
            elapsed = (perf_counter_ns() - started) / 1e6
            observed.setdefault(name, []).append(elapsed)
        fingerprints = {sha256((root / ("workload-" + name + ".csv")).read_bytes()).hexdigest()
                        for name, _ in arms}
        assert len(fingerprints) == 1
    return dict(source_sha256=sha256(raw).hexdigest(), source_bytes=len(raw), repetitions=copies,
                workload_bytes=len(payload), output_sha256=fingerprints.pop(), time_ms=observed,
                median_ms={name: median(samples) for name, samples in observed.items()})


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--pinned-controls", type=Path)
    parser.add_argument("--repetitions", type=int, default=0)
    args = parser.parse_args()
    if args.repetitions < 0 or (args.repetitions and not args.pinned_controls):
        parser.error("performance trials require pinned controls and a positive repeat count")
    with TemporaryDirectory(prefix="mizume-csv-migration-") as directory:
        root = Path(directory)
        controls = None
        if args.pinned_controls:
            controls = root / "controls"
            controls.mkdir()
            compile_controls(args.pinned_controls.resolve(), controls)
        result = study(args.binary.resolve(), root, controls, args.repetitions)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
