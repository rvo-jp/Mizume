"""Check ordered parallel summaries when two control flags affect a file fold."""

import argparse
import csv
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from platform import machine, system
from statistics import median
from tempfile import TemporaryDirectory

from benchmarks.file_folds.derive_coupled_join import function, get, record_value
from benchmarks.file_folds.derive_finite_join import CAPACITY, condition, fixtures
from benchmarks.file_folds.derive_variable_join import approve, publish
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_process import measured


CR, LF, QUOTE = 13, 10, 34
COUNTER_EXCEPTION = 7


def make_update(edit, record, fields, nonlinear, sticky):
    state_type = {"record": record}
    quoted_field, count_field, prior_field = fields
    state = edit.node("parameter", name="state", ty=state_type)
    byte, = edit.parameters(("byte",))
    quoted = edit.node("let", name="quoted", ty="bool", value=get(edit, state, quoted_field))
    count = edit.node("let", name="count", ty="i32", value=get(edit, state, count_field))
    prior = edit.node("let", name="previous_cr", ty="bool", value=get(edit, state, prior_field))

    def matches(value):
        return edit.binary("equal", edit.read(byte), edit.integer(value))

    def assign(binding, value):
        return edit.node("set", binding=binding, value=value)

    closing = edit.binary("and", edit.read(prior), matches(LF))
    increment = assign(count, edit.binary("add", edit.read(count), edit.integer(1)))
    count_outside = condition(edit, edit.read(quoted), [], [increment])
    keep_row = condition(edit, closing, [count_outside])
    clear_quote = assign(quoted, edit.node("bool", value=False))
    open_quote = assign(quoted, edit.node("bool", value=True))
    toggle = condition(edit, edit.read(quoted), [clear_quote], [open_quote])
    update_mode = condition(edit, matches(QUOTE), [toggle])
    clear_cr = assign(prior, edit.node("bool", value=False))
    if sticky:
        set_cr = assign(prior, edit.node("bool", value=True))
        toggle_cr = condition(edit, edit.read(prior), [clear_cr], [set_cr])
        cr_only = condition(edit, matches(CR), [toggle_cr])
        next_prior = condition(edit, edit.read(quoted), [], [cr_only])
    else:
        capture_cr = assign(prior, matches(CR))
        next_prior = condition(edit, edit.read(quoted), [clear_cr], [capture_cr])
    statements = [quoted, count, prior, keep_row, update_mode, next_prior]
    if nonlinear:
        at_limit = edit.binary("equal", edit.read(count), edit.integer(COUNTER_EXCEPTION))
        force = edit.binary("and", at_limit, matches(ord("S")))
        statements.append(condition(edit, force, [assign(prior, edit.node("bool", value=True))]))
    result = record_value(edit, record, fields, [edit.read(quoted), edit.read(count), edit.read(prior)])
    return function(edit, "scan_byte", [state, byte], result, state_type, statements=statements)


def seed(binary, graph, *, nonlinear=False, sticky=False, swap_mode_fields=False):
    edit = GraphEdits()
    # Keep field IDs and layout in a different order to exercise mode bit assignment.
    count = edit.node("record_field", name="rows", ty="i32")
    prior = edit.node("record_field", name="previous_cr", ty="bool")
    quote = edit.node("record_field", name="quoted", ty="bool")
    fields = [quote, count, prior]
    layout = list(reversed(fields)) if swap_mode_fields else fields
    record = edit.node("record_type", name="CrlfState", fields=layout)
    state_type = {"record": record}
    step = make_update(edit, record, fields, nonlinear, sticky)
    incoming, outgoing, quoted, previous, initial = [
        edit.node("parameter", name=name, ty=ty)
        for name, ty in (("input", "path"), ("output", "path"),
                         ("quoted", "bool"), ("previous_cr", "bool"), ("seed", "i32"))
    ]
    state = edit.node("parameter", name="state", ty=state_type)
    byte, = edit.parameters(("byte",))
    update = edit.node("call", function=step, args=[edit.read(state), edit.read(byte)])
    before = record_value(edit, record, fields, [edit.read(quoted), edit.read(initial), edit.read(previous)])
    fold = edit.node("fold_file", path=edit.read(incoming), initial=before, state=state, byte=byte,
                     update=update, max_buffer_bytes=CAPACITY)
    report = edit.node("let", name="report", ty=state_type, value=fold)
    buffer = edit.node("byte_buffer", name="output")
    statements = [report, buffer, edit.node("append_i32", buffer=buffer, value=get(edit, report, count))]
    for field in (quote, prior):
        statements.append(edit.node("append_byte", buffer=buffer, value=edit.integer(LF)))
        tags = [edit.node("append_i32", buffer=buffer, value=edit.integer(flag)) for flag in (1, 0)]
        statements.append(condition(edit, get(edit, report, field), tags[:1], tags[1:]))
    statements.append(edit.node("save_bytes", buffer=buffer, path=edit.read(outgoing)))
    entry = function(edit, "crlf_rows", [incoming, outgoing, quoted, previous, initial], edit.integer(0),
                     "i32", statements=statements)
    edit.requests.append(dict(op="set_entry", entry=entry))
    edit.node("requirement", statement="CRLF inside a quoted field is not a record separator",
              retained=True, targets=[entry], inputs=["input", "output", False, False, 0], exit_code=0,
              files=dict(setup=dict(input='1,"a\r\nb",c\r\n'), expect=dict(output=f"1\n0\n{int(sticky)}")))
    edit.commit(binary, graph)


def boundary_case(size):
    prefix, suffix = b'1,"inside\r\n",', b"\r\n"
    # The carriage return ends the requested prefix. The line feed begins the next segment.
    return prefix + b"x" * (size - len(prefix) - 1) + suffix


def parse(data):
    previous = csv.field_size_limit(max(csv.field_size_limit(), len(data)))
    try:
        return sum(1 for _ in csv.reader(StringIO(data.decode("ascii"), newline=""), strict=True))
    finally:
        csv.field_size_limit(previous)


def inputs():
    all_data = fixtures()
    aligned = boundary_case(CAPACITY // 4)
    final = b"2,x,tail\r\n"
    aligned += b"3,x," + b"y" * (CAPACITY - len(aligned) - 4 - len(final)) + final
    assert len(aligned) == CAPACITY and aligned[CAPACITY // 4 - 1:CAPACITY // 4 + 1] == b"\r\n"
    spanning = boundary_case(CAPACITY) + final
    assert spanning[CAPACITY - 1:CAPACITY + 1] == b"\r\n"
    all_data.update(split_crlf=aligned, split_buffer=spanning)
    observed = {name: (data, (False, False, 0), (parse(data), 0, 0)) for name, data in all_data.items()}
    full_window = b"\n" + b"x" * (CAPACITY - 3) + b"\r\n"
    for quote in (False, True):
        for prior in (False, True):
            label = f"{int(quote)}{int(prior)}"
            observed[f"empty_mode_{label}"] = (b"", (quote, prior, 37), (37, quote, prior))
            rows = 37 if quote else 38 + int(prior)
            observed[f"active_mode_{label}"] = (full_window, (quote, prior, 37), (rows, quote, 0))
    observed.update(
        started_cr=(b"\n", (False, True, 0), (1, 0, 0)),
        started_quoted=(b'\n"\r\n', (True, True, 0), (1, 0, 0)),
        ended_cr=(b"1,2,3\r", (False, False, 5), (5, 0, 1)),
        ended_quoted=(b'1,"open\r\n', (False, False, 5), (5, 1, 0)),
        wrapping=(b"a\r\n", (False, False, 2**31 - 1), (-2**31, 0, 0)),
    )
    return observed


def observe(program, data, initial, expected):
    source = program.parent / "input"
    output = program.parent / "output"
    source.write_bytes(data)
    values = [str(value).lower() for value in initial]
    status, sample = measured([program, source, output, *values])
    actual = tuple(map(int, output.read_text().splitlines()))
    assert (status, actual) == (0, expected), (program, actual, expected)
    return sample


def study(binary, directory, repetitions, reference_binary):
    graph = directory / "rows.spg.json"
    seed(binary, graph)
    source = graph.read_bytes()
    git(directory, "init", "--quiet")
    baseline = approve(graph)
    variants = {name: publish(binary, graph, baseline, name, lanes, revision=1, proof_field="finite_folds")
                for name, lanes in (("serial", 1), ("parallel", 4))}
    assert variants["parallel"]["profile"]["reset_mode_folds"] == 1
    if reference_binary is not None:
        reference = publish(reference_binary, graph, baseline, "previous_parallel", 4, revision=1,
                            proof_field="finite_folds")
        assert "reset_mode_folds" not in reference["profile"], reference
        variants["previous_parallel"] = reference
    assert graph.read_bytes() == source
    scenarios = inputs()
    for data, initial, expected in scenarios.values():
        for variant in variants:
            observe(directory / variant, data, initial, expected)

    large = scenarios["large"]
    # Prepare input outside each timed child. The measured interval is the exact executable run.
    durations = {name: [] for name in variants}
    for index in range(repetitions):
        for name in (tuple(variants) if index % 2 == 0 else reversed(tuple(variants))):
            durations[name].append(observe(directory / name, *large))

    refusing = directory / "counter_condition"
    refusing.mkdir()
    alternate = refusing / graph.name
    seed(binary, alternate, nonlinear=True)
    git(refusing, "init", "--quiet")
    alternate_baseline = approve(alternate)
    fallback = publish(binary, alternate, alternate_baseline, "fallback", 4, revision=1,
                       proof_field="finite_folds", expected_parallel=False)
    reasons = fallback["profile"]["skipped"]
    assert reasons == {"counter_dependent_transition": 1}, fallback
    observe(refusing / "fallback", b"\r\nS\n", (False, False, COUNTER_EXCEPTION - 1),
            (COUNTER_EXCEPTION + 1, 0, 0))
    sticky = directory / "sticky_cr"
    sticky.mkdir()
    sticky_graph = sticky / graph.name
    seed(binary, sticky_graph, sticky=True)
    git(sticky, "init", "--quiet")
    sticky_baseline = approve(sticky_graph)
    sticky_release = publish(binary, sticky_graph, sticky_baseline, "sticky", 4, revision=1,
                             proof_field="finite_folds")
    assert "reset_mode_folds" not in sticky_release["profile"], sticky_release
    initial_lf = b"\n" + b"x" * (CAPACITY - 1)
    for quoted in (False, True):
        for prior in (False, True):
            rows = 37 + int(prior and not quoted)
            observe(sticky / "sticky", initial_lf, (quoted, prior, 37), (rows, quoted, prior))
    return dict(platform=system(), machine=machine(), source_sha256=sha256(source).hexdigest(),
                capacity=CAPACITY, publication=variants, fallback=fallback, no_reset=sticky_release,
                independent={name: dict(bytes=len(data), initial=initial, expected=expected)
                             for name, (data, initial, expected) in scenarios.items()},
                medians_ms={name: median(row["wall_ns"] for row in rows) / 1e6 for name, rows in durations.items()},
                observations=durations)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--reference-binary", type=Path,
                        help="also compare the prior two-flag compiler without mode reuse")
    parser.add_argument("--repetitions", type=int, default=12)
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("repetitions must be positive")
    with TemporaryDirectory(prefix="mizume-crlf-join-") as directory:
        reference = args.reference_binary.resolve() if args.reference_binary else None
        report = study(args.binary.resolve(), Path(directory).resolve(), args.repetitions, reference)
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
