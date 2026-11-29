"""Evaluate the same declarative report constructor on UTF-8 and CSV."""

from argparse import ArgumentParser
import json
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory

from benchmarks.support import call
from benchmarks.files.csv_records.records import BEGIN, END, PHYSICAL_BLANK, QUOTED_LF, grammar, scan

from .report_definition import Edge, Machine, Observation, assemble
from .report_recipe import decode, encode, wire_size
from .utf8_report import PRODUCTIONS, fixtures, octet_rules, reference

WINDOW = 4 * 1024**2
LIMIT = 128 * 1024**2


def utf8_machine():
    grammar = octet_rules(PRODUCTIONS)
    bad = len(grammar)
    rows = []
    for mode, edges in enumerate(grammar):
        row = []
        for action in edges:
            events = [("token_start", 1)] if mode == 0 else []
            if action < 0:
                next_mode = bad
                events.append(("first_bad", 1))
            else:
                next_mode = action >> 2
                units = action & 3
                if units:
                    events.extend((("token_end", 1), ("utf16_width", units)))
            row.append(Edge(next_mode, tuple(events)))
        rows.append(tuple(row))
    rows.append((Edge(bad),) * 256)
    endings = tuple((mode == 0, ()) for mode in range(bad + 1))
    return Machine(tuple(rows), endings)


def csv_machine(*, observe_blank=False):
    old = grammar(True)
    names = ((BEGIN, "row_begin"), (END, "row_end"), (QUOTED_LF, "quoted_lf"))

    def events(action):
        events = [(name, 1) for flag, name in names if action & flag]
        if observe_blank and action & PHYSICAL_BLANK and action & END:
            events.append(("blank_end", 1))
        return tuple(events)

    rows = tuple(tuple(Edge(target, events(action)) for target, action in row)
                 for row in old.transitions)
    ends = tuple((action is not None, events(action or 0)) for action in old.final)
    return Machine(rows, ends)


def utf8_data():
    observations = (
        Observation("accepted", "valid"),
        Observation("points", "count", "token_end"),
        Observation("units", "count", "utf16_width"),
        Observation("error_at", "error", "first_bad", "token_start"),
    )
    return utf8_machine(), observations, True, "a💡".encode(), (2, 3, -1)


def csv_data():
    observations = (
        Observation("accepted", "valid"),
        Observation("rows", "count", "row_end", skip_first=True),
        Observation("quoted_lf", "count", "quoted_lf"),
        Observation("last_begin", "start", "row_end", "row_begin", skip_first=True),
        Observation("last_end", "end", "row_end", "row_begin", skip_first=True),
    )
    return csv_machine(), observations, False, b"a,b\n1,2\n", (1, 0, 4, 8)


def csv_reference(data):
    rules = grammar(True)
    result = scan(rules, data, (0, len(data)))
    if result is None:
        return None
    count, (begin, end) = result
    mode = rules.initial
    quoted = 0
    for byte in data:
        mode, action = rules.transitions[mode][byte]
        quoted += int(bool(action & QUOTED_LF))
    return max(0, count - 1), quoted, begin if count > 1 else -1, end if count > 1 else -1


def sample_csv():
    from itertools import product
    for size in range(5):
        for cells in product(b'a,"\r\n', repeat=size):
            yield bytes(cells)
    yield b'a,b\n1,"' + b"x" * (WINDOW + 1) + b'\r\nmore"\r\n2,finish'


def test(binary, root, kind, *, fixture_limit):
    if kind == "utf8":
        supplied = utf8_data()
        samples = fixtures()
        oracle = lambda blob: reference(blob, False)
    else:
        supplied = csv_data()
        samples = sample_csv()
        oracle = csv_reference
    machine, observations, malformed_output, example, expected = supplied
    graph = root / "program.spg.json"
    recipe = encode(machine, observations, consume_invalid=malformed_output, error_at_offender=False,
                    capacity=WINDOW, limit=LIMIT, example=(example, expected))
    machine, observations, policy = decode(recipe)
    result, columns, offset_policy, edits = assemble(binary, graph, machine, observations, **policy)
    reply, payload = call(binary, graph, "deliver", dict(
        revision=1, edits=[], output="report", fold_parallel_lanes=4))
    assert not reply["isError"], payload
    native = payload["artifact"]["output"]
    test_input, output = root / "test.in", root / "test.out"
    count = 0
    for blob in samples:
        if fixture_limit is not None and count >= fixture_limit:
            break
        test_input.write_bytes(blob)
        output.write_bytes(b"unchanged")
        expected = oracle(blob)
        normalized = b"unchanged" if expected is None else "".join(f"{item}\n" for item in expected).encode()
        observed = run([native, test_input, output], capture_output=True, timeout=15)
        assert observed.returncode == (65 if expected is None else 0), (blob[:40], observed)
        assert output.read_bytes() == normalized, (blob[:40], expected, output.read_bytes())
        count += 1
    return dict(kind=kind, native_cases=count, expanded_edits=edits, recipe_json_bytes=wire_size(recipe),
                fields=columns, function=result,
                offset_policy=offset_policy, parallel=payload.get("fold_parallel"))


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("mizume", type=Path)
    parser.add_argument("kind", choices=("utf8", "csv"))
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-report-declaration-") as path:
        print(json.dumps(test(args.mizume.resolve(), Path(path), args.kind, fixture_limit=args.limit), indent=2))
