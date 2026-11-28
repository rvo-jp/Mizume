"""Calibrate finite byte transformations built from typed sequential SPGs."""

from argparse import ArgumentParser
from collections import deque
from ctypes import CDLL, c_int32
from dataclasses import dataclass
from itertools import product
import json
import os
from pathlib import Path
import re
from subprocess import run
from tempfile import TemporaryDirectory

from benchmarks.file_folds.derive_coupled_join import function
from benchmarks.file_folds.derive_finite_join import condition
from benchmarks.native.native_format import SHARED_COMPILER_OPTIONS, library_name
from benchmarks.support import GraphEdits, ROOT, call, git


VARIANTS = (
    "squeeze_early", "squeeze_late", "squeeze_underscore", "squeeze_fault", "newline", "drop_cr",
    "squeeze_carriage",
)


@dataclass(frozen=True)
class Transition:
    state: int
    output: bytes


@dataclass(frozen=True)
class Transducer:
    rows: tuple[tuple[Transition, ...], ...]
    finish: tuple[bytes, ...]

    def advance(self, state, data):
        output = bytearray()
        for byte in data:
            action = self.rows[state][byte]
            output.extend(action.output)
            state = action.state
        return Transition(state, bytes(output))

    def observe(self, data):
        prefix = self.advance(0, data)
        return prefix.output + self.finish[prefix.state]


def compose(first, second):
    width = len(second.rows)
    rows, finals = [], []
    for left, right in product(range(len(first.rows)), range(width)):
        row = []
        for transition in first.rows[left]:
            next_step = second.advance(right, transition.output)
            row.append(Transition(transition.state * width + next_step.state, next_step.output))
        end = second.advance(right, first.finish[left])
        finals.append(end.output + second.finish[end.state])
        rows.append(tuple(row))
    return Transducer(tuple(rows), tuple(finals))


def output_bound(machine, budget, *, end=True, alphabet=range(256)):
    """Maximum emitted bytes from each start state over at most budget bytes."""
    size = len(machine.rows)
    matrix = [[-1] * size for _ in range(size)]
    for state, row in enumerate(machine.rows):
        matrix[state][state] = 0
        for byte in alphabet:
            edge = row[byte]
            matrix[state][edge.state] = max(matrix[state][edge.state], len(edge.output))

    def multiply(left, right):
        return max((a + b for a, b in zip(left, right, strict=True) if a >= 0 and b >= 0), default=-1)

    result = [len(final) if end else 0 for final in machine.finish]
    while budget:
        if budget & 1:
            result = [multiply(row, result) for row in matrix]
        budget >>= 1
        if budget:
            columns = tuple(zip(*matrix, strict=True))
            matrix = [[multiply(row, col) for col in columns] for row in matrix]
    return result


def remove_prefix(left, right):
    length = 0
    for before, after in zip(left, right):
        if before != after:
            break
        length += 1
    return left[length:], right[length:]


def equivalent(left, right, alphabet=range(256)):
    if left.finish[0] != right.finish[0]:
        return {"status": "different", "input": []}
    queue = deque([(0, 0, b"", b"", b"")])
    visited = {(0, 0): (b"", b"")}
    compared = 0
    while queue:
        a, b, earlier, later, prefix = queue.popleft()
        for byte in alphabet:
            old, new = left.rows[a][byte], right.rows[b][byte]
            compared += 1
            key = (old.state, new.state)
            early, late = remove_prefix(earlier + old.output, later + new.output)
            if early + left.finish[key[0]] != late + right.finish[key[1]]:
                return {"status": "different", "input": list(prefix + bytes([byte]))}
            if key in visited:
                # Each pair has a unique compatible residual: it must cancel at EOF.
                assert visited[key] == (early, late)
                continue
            visited[key] = early, late
            queue.append((*key, early, late, prefix + bytes([byte])))
    return {"status": "equivalent", "reachable_pairs": len(visited), "checked_steps": compared}


def step(variant, graph):
    state, byte = graph.parameters(("state", "byte"))
    result = graph.node("let", name="transition", ty="i32", value=graph.integer(0))
    eof = lambda: graph.binary("equal", graph.read(byte), graph.integer(-1))
    active = lambda: graph.binary("equal", graph.read(state), graph.integer(1))

    def assign(pending, *emission):
        packed = graph.integer((int(pending) << 18) + (len(emission) << 16))
        for position, item in enumerate(emission):
            value = graph.read(byte) if item is None else graph.integer(item)
            if position:
                value = graph.binary("multiply", value, graph.integer(256))
            packed = graph.binary("add", packed, value)
        return graph.node("set", binding=result, value=packed)

    def matches(char):
        return graph.binary("equal", graph.read(byte), graph.integer(ord(char)))

    def interval(start, end):
        return graph.binary("and", graph.binary("less_than", graph.integer(ord(start) - 1), graph.read(byte)),
                            graph.binary("less_than", graph.read(byte), graph.integer(ord(end) + 1)))

    if variant.startswith("squeeze_"):
        accepted = graph.binary("or", interval("A", "Z"),
                                graph.binary("or", interval("a", "z"), interval("0", "9")))
        if variant in ("squeeze_underscore", "squeeze_fault"):
            accepted = graph.binary("or", accepted, matches("_"))
        if variant == "squeeze_fault":
            accepted = graph.binary("or", accepted, matches("["))
        if variant == "squeeze_carriage":
            accepted = graph.binary("or", accepted, matches("\r"))
        if variant == "squeeze_early":
            delimiter = condition(graph, active(), [assign(True)], [assign(True, 10)])
            ordinary = condition(graph, accepted, [assign(False, None)], [delimiter])
            control = condition(graph, eof(), [], [ordinary])
        else:
            end = condition(graph, active(), [assign(False, 10)])
            visible = condition(graph, active(), [assign(False, 10, None)], [assign(False, None)])
            ordinary = condition(graph, accepted, [visible], [assign(True)])
            control = condition(graph, eof(), [end], [ordinary])
    elif variant == "newline":
        end = condition(graph, active(), [assign(False, 13)])
        with_pending = condition(graph, matches("\r"), [assign(True, 13)], [assign(False, 13, None)])
        only_pending = condition(graph, matches("\n"), [assign(False, 10)], [with_pending])
        without_pending = condition(graph, matches("\r"), [assign(True)], [assign(False, None)])
        ordinary = condition(graph, active(), [only_pending], [without_pending])
        control = condition(graph, eof(), [end], [ordinary])
    else:
        assert variant == "drop_cr"
        omitted = graph.binary("or", eof(), matches("\r"))
        control = condition(graph, omitted, [], [assign(False, None)])
    update = function(graph, "transition", [state, byte], graph.read(result), "i32",
                      statements=[result, control])
    graph.node("module", name="transform", functions=[update], exports=[update])
    graph.node("c_export", symbol="transition", function=update, arity=2)


def decode(value):
    if value < 0 or value >= 2**19:
        raise ValueError("a transition leaves the declared finite state space")
    size = (value >> 16) & 3
    payload = value & 65535
    if size > 2 or payload >= 256**size:
        raise ValueError("invalid output payload")
    return Transition(value >> 18, payload.to_bytes(size, "little"))


def build(binary, root, variant):
    graph = root / f"{variant}.spg.json"
    edits = GraphEdits()
    step(variant, edits)
    edits.commit(binary, graph)
    artifact = library_name(variant)
    reply, result = call(binary, graph, "build", dict(output=artifact, artifact="dylib"))
    if reply["isError"]:
        raise ValueError(result)
    image = CDLL(str(root / artifact))
    transition = image.transition
    transition.argtypes = (c_int32, c_int32)
    transition.restype = c_int32
    return enumerate_transitions(transition)


def enumerate_transitions(transition):
    rows = tuple(tuple(decode(transition(state, byte)) for byte in range(256)) for state in range(2))
    finish = tuple(decode(transition(state, -1)).output for state in range(2))
    return Transducer(rows, finish)


def calibrate(variants):
    cases = tuple(bytes(word) for n in range(5) for word in product(b"#\n\rAa", repeat=n))
    for case in cases:
        words = bytes(value if 48 <= value <= 57 or 65 <= value <= 90 or 97 <= value <= 122 else 10
                      for value in case)
        squeezed = bytes(value for index, value in enumerate(words)
                         if value != 10 or index == 0 or words[index - 1] != 10)
        assert variants["squeeze_early"].observe(case) == variants["squeeze_late"].observe(case) == squeezed
        assert variants["newline"].observe(case) == case.replace(b"\r\n", b"\n")
    same = equivalent(variants["squeeze_early"], variants["squeeze_late"])
    changed = equivalent(variants["newline"], variants["drop_cr"])
    assert same["status"] == "equivalent" and changed == {"status": "different", "input": [13]}
    witness = bytes(changed["input"])
    assert variants["newline"].observe(witness) != variants["drop_cr"].observe(witness)
    allowed = tuple(byte for byte in range(256) if byte != ord("_"))
    scoped = equivalent(variants["squeeze_early"], variants["squeeze_underscore"], allowed)
    intentional = equivalent(variants["squeeze_early"], variants["squeeze_underscore"])
    fault = equivalent(variants["squeeze_early"], variants["squeeze_fault"], allowed)
    assert scoped["status"] == "equivalent"
    assert intentional == {"status": "different", "input": [ord("_")]}
    assert fault == {"status": "different", "input": [ord("[")]}
    assert bytes(fault["input"]) not in cases
    composed = variants["normal_then_squeeze"]
    dropped = variants["drop_then_squeeze"]
    redundant = equivalent(composed, variants["squeeze_late"])
    downstream_fault = equivalent(composed, dropped)
    assert redundant["status"] == "equivalent"
    assert downstream_fault == {"status": "different", "input": [13]}
    internal = b"0\r0"
    assert composed.observe(internal) == b"0\n0" and dropped.observe(internal) == b"00"
    assert all(composed.observe(case) == variants["squeeze_late"].observe(case) for case in cases)
    independent_change = equivalent(compose(variants["newline"], variants["squeeze_underscore"]),
                                    variants["squeeze_underscore"])
    conflicting_change = equivalent(compose(variants["newline"], variants["squeeze_carriage"]),
                                    variants["squeeze_carriage"])
    assert independent_change["status"] == "equivalent"
    assert conflicting_change == {"status": "different", "input": [13, 10]}
    bounds = {}
    for name, machine in variants.items():
        assert output_bound(machine, 4, alphabet=b"#\n\rAa")[0] == max(len(machine.observe(case)) for case in cases)
        bounds[name] = dict(total=output_bound(machine, 64 * 1024 * 1024)[0],
                            chunk=max(output_bound(machine, 32768, end=False)))
    assert bounds["normal_then_squeeze"] == {"total": 64 * 1024 * 1024, "chunk": 32768 + 1}
    assert bounds["newline"] == {"total": 64 * 1024 * 1024, "chunk": 32768 + 1}
    return dict(output_bounds=bounds, squeeze=same, line_endings=changed, exhaustive_short_inputs=len(cases),
                underscore=dict(except_underscore=scoped, intentional_change=intentional, outside_policy=fault),
                pipeline=dict(removable_normalization=redundant, changed_consumer=downstream_fault,
                              interior_example=list(internal), omit_after_underscore=independent_change,
                              omit_after_preserving_carriage_return=conflicting_change))


def native_program(root, name, transitions, *, max_input, max_output, block=32768, accepted=None):
    states = len(transitions.rows)
    width = max(1, max(map(len, transitions.finish)),
                max(len(item.output) for row in transitions.rows for item in row))
    if states > 256 or width > 16:
        raise ValueError("the native fixture bounds the state count and per-step writes")
    def c_entry(transition):
        payload = ", ".join(map(str, transition.output or b"\0"))
        return f"{{{transition.state}, {len(transition.output)}, {{{payload}}}}}"

    maximum = max(output_bound(transitions, block, end=False))
    rows = [f"#define OUTPUT_WIDTH {width}", f"#define OUTPUT_BUFFER {max(1, maximum)}",
            "struct transition { unsigned char state, length, bytes[OUTPUT_WIDTH]; };",
            f"static const struct transition steps[{states}][256] = {{"]
    rows.extend("    {" + ", ".join(map(c_entry, row)) + "}," for row in transitions.rows)
    rows.append("};")
    rows.append(f"static const struct transition finish[{states}] = {{" +
                ", ".join(c_entry(Transition(0, payload)) for payload in transitions.finish) + "};")
    if accepted is not None:
        assert len(accepted) == states
        rows += ["#define RESTRICTED_DOMAIN 1",
                 "static const unsigned char accepting[] = {" +
                 ", ".join(str(int(state)) for state in accepted) + "};"]
    (root / "transitions.h").write_text("\n".join(rows) + "\n")
    program = root / name
    run(["clang", "-std=c17", "-O3", "-DMIZUME_BYTE_LIMIT=8388608",
         f"-DINPUT_BUFFER={block}", f"-DINPUT_LIMIT={max_input}", f"-DOUTPUT_LIMIT={max_output}",
         "-I", root, Path(__file__).with_name("stream_transducer_runtime.c"), "-o", program],
        check=True, capture_output=True, timeout=30)
    return program


def git_normalize(root, data):
    digest = run(["git", "hash-object", "-w", "--stdin", "--path=sample.txt"],
                 cwd=root, input=data, check=True, capture_output=True, timeout=30).stdout.decode().strip()
    return run(["git", "cat-file", "blob", digest], cwd=root, check=True,
               capture_output=True, timeout=30).stdout


def native_calibration(root, variants, gnu_tr):
    limit = 64 * 1024 * 1024
    programs = {name: native_program(root, name, variants[name], max_input=limit, max_output=limit)
                for name in ("squeeze_early", "squeeze_late", "newline", "normal_then_squeeze")}
    git(root, "init", "--quiet")
    (root / ".gitattributes").write_text("sample.txt text eol=lf\n")
    git(root, "config", "core.autocrlf", "false")
    git(root, "config", "core.safecrlf", "false")
    source, output = root / "source", root / "output"
    fixtures = (
        b"", b"\r", b"\n", b"\r\r\n", b"\rA\r\nB\r", b"a--b\0c.-de!",
        bytes(range(256)), b"A" * 32767 + b"\r\nB", b"A" * 32767 + b"!#B",
    )
    for data in fixtures:
        source.write_bytes(data)
        expected = variants["squeeze_early"].observe(data)
        assert variants["newline"].observe(data) == git_normalize(root, data)
        if gnu_tr:
            reference = run([gnu_tr, "-cs", "A-Za-z0-9", "\\n"], input=data,
                            env={**os.environ, "LC_ALL": "C"}, capture_output=True, check=True, timeout=10)
            assert reference.stdout == expected, (data[:40], reference.stdout[:40], expected[:40])
        for name, program in programs.items():
            run([program, source, output], check=True, timeout=10)
            assert output.read_bytes() == variants[name].observe(data)

    size = 32 * 1024 * 1024
    line = b"Aa08\r\nBb29 --XYZ _data\r\n"
    data = (line * (1 + size // len(line)))[:size]
    source.write_bytes(data)
    word_stream = re.sub(rb"[^A-Za-z0-9]+", b"\n", data)
    normalized = data.replace(b"\r\n", b"\n")
    for name, program in programs.items():
        run([program, source, output], check=True, timeout=20)
        reference = normalized if name == "newline" else word_stream
        assert output.read_bytes() == reference, name

    # Force publication errors after opening or partially writing the temporary file.
    limited = native_program(root, "limited", variants["newline"], max_input=8, max_output=4, block=2)
    previous = b"old output"
    output.write_bytes(previous)
    missing = root / "missing"
    assert run([limited, missing, output], timeout=5).returncode == 74
    for data in (b"123456789", b"123456", b"1234\r"):
        source.write_bytes(data)
        assert run([limited, source, output], timeout=5).returncode == 65
        assert output.read_bytes() == previous
        assert not list(root.glob(".mizume-stream.*"))
    source.write_bytes(b"b\r\na")
    run([limited, source, source], check=True, timeout=5)
    assert source.read_bytes() == b"b\na"
    directory = root / "destination-directory"
    directory.mkdir()
    assert run([limited, source, directory], timeout=5).returncode == 74
    assert directory.is_dir() and not list(root.glob(".mizume-stream.*"))
    return dict(native_fixtures=len(fixtures) * len(programs), git_fixtures=len(fixtures),
                gnu_tr_fixtures=len(fixtures) if gnu_tr else None,
                failure_and_alias_checks=6, large_input_bytes=size, large_artifacts=len(programs))


def controls(root, variants):
    source = Path(__file__).with_name("stream_transducer_control")
    languages = {
        "cpp": (source.with_suffix(".cpp"), ["clang++", "-std=c++20", "-O2", *SHARED_COMPILER_OPTIONS]),
        "rust": (source.with_suffix(".rs"), ["rustc", "--edition=2024", "--crate-type=cdylib", "-O"]),
    }
    results = {}
    for language, (file, compiler) in languages.items():
        artifact = root / library_name(language)
        run([*compiler, file, "-o", artifact], check=True, timeout=30)
        image = CDLL(str(artifact))
        transition = image.transition
        transition.argtypes = (c_int32, c_int32, c_int32)
        transition.restype = c_int32
        for index, name in enumerate(VARIANTS):
            table = enumerate_transitions(lambda state, byte: transition(index, state, byte))
            assert table == variants[name], (language, name)
        results[language] = len(VARIANTS) * 2 * 257
    return results


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--gnu-tr", type=Path)
    options = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-transducers-") as temporary:
        root = Path(temporary).resolve()
        variants = {variant: build(options.binary.resolve(), root, variant)
                    for variant in VARIANTS}
        variants["normal_then_squeeze"] = compose(variants["newline"], variants["squeeze_late"])
        variants["drop_then_squeeze"] = compose(variants["drop_cr"], variants["squeeze_late"])
        report = calibrate(variants)
        report.update(native_calibration(root, variants, options.gnu_tr and options.gnu_tr.resolve()))
        report["source_control_transitions"] = controls(root, variants)
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
