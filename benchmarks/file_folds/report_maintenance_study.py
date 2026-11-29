"""Matched maintenance trial over the artifacts from live CSV construction."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
import platform
from random import Random
from shutil import copyfile
from tempfile import TemporaryDirectory

from benchmarks.files.csv_records.records import BEGIN, END, grammar
from benchmarks.support import commit, git

from .report_agent_study import (
    codex_trial, compile_control, evaluate, grade, launch, prepare_lexer, reference, serve,
)
from .report_definition import Observation, Prior, prepare
from .report_definition_cases import LIMIT, WINDOW, csv_machine
from .report_evolution import trial_revision
from .report_recipe import wire_size


FIXTURE = b"A,B\n1,2\n"
VERIFICATION = (
    b"\n", b"\n\n", b"\nrecord", b"header\n\r\n\n", b"header\r\n  \r\n\t\n,\n",
    b'header\r\n""\r\n",\n"\r\n\r\n', b'""\r\n"",\n\n",\n"\n\n',
    b'header\n"end"\r\n\r',
)
PROMPT = """The existing CSV file reporter is approved. Keep its command 'report' and its exact old
four-line output. Add 'report-v2', with the same two path arguments and error/limit behavior,
then a fifth decimal line counting physical blank data records. Count a record that consists
solely of LF or CRLF. Leave out the first logical record, even if it is blank. A delimiter,
whitespace, quoted empty field, or line break inside a quoted field does not count. Reuse the
existing report in both outputs. The evaluator rebuilds and executes both commands from this
revision. Do not change the resource, invalid CSV or existing output contracts.
"""
TOOL = {
    "name": "extend_report",
    "description": (
        "Add one observation, preserve previously approved result fields and acceptance, "
        "keep the existing four-line report, and publish both report and report-v2. "
        "Choose the lexer event to count from row_end, quoted_lf, and blank_end (a physically "
        "empty record has completed), and the optional event that must have already "
        "occurred before this count begins. The fifth field name is empty_data_records."
    ),
    "inputSchema": {"type": "object", "additionalProperties": False,
                    "properties": {"event": {"enum": ["row_end", "quoted_lf", "blank_end"]},
                                   "after": {"enum": ["row_end", "blank_end", ""]}},
                    "required": ["event", "after"]},
}


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def old_settings(request):
    return dict(consume_invalid=False, error_at_offender=False, capacity=WINDOW, limit=LIMIT,
                example=(FIXTURE, request["fixture_report"]))


def approve(work, authority):
    original = work / "published"
    graph = authority / "program.spg.json"
    copyfile(original / "report.spg.json", graph)
    copyfile(original / "submitted.json", authority / "construction.json")
    git(authority, "init", "--quiet")
    commit(authority, "Approve the first report and its declared observations")


def extended(binary, workspace, authority, arguments):
    publication_dir = workspace / "release"
    if publication_dir.exists():
        raise ValueError("an extended report has already been published")
    observed, previous = arguments["event"], arguments["after"]
    if observed not in ("row_end", "quoted_lf", "blank_end") or previous not in ("row_end", "blank_end", ""):
        raise ValueError("select a lexer event and a preceding event from the advertised choices")
    submitted = json.loads((authority / "construction.json").read_bytes())
    request = submitted["request"]
    previous_fields = tuple(Observation(**row) for row in request["observations"])
    new_field = Observation("empty_data_records", "count", observed, after=previous)
    names = [field.name for field in previous_fields]
    if new_field.name in names:
        raise ValueError("the requested observation already has a published name")
    accepted = Observation("accepted", "valid")
    baseline = prepare(csv_machine(), (accepted, *previous_fields), **old_settings(request))
    if baseline.fields != submitted["fields"] or baseline.function != submitted["function"]:
        raise ValueError("the approved authoring metadata does not match the stored boundary")
    ancestor = git(authority, "rev-parse", "HEAD").stdout.strip()
    saved = authority / "program.spg.json"
    if saved.read_bytes() != git(authority, "show", "HEAD:program.spg.json").stdout.encode():
        raise ValueError("the starting program has changed since approval")
    snapshot = json.loads(saved.read_bytes())
    owned = set(map(int, snapshot["nodes"]))
    states = csv_machine(observe_blank=True)
    observations = (new_field, accepted, *previous_fields)
    api = baseline.fields["accepted"]
    conditions = [dict(commit=ancestor, domain=dict(direction="extend", accept=api)),
                  dict(commit=ancestor, field=api)]

    def candidate(projection, retired=()):
        anchors = {name: id for name, id in baseline.anchors.items() if name not in retired}
        prior = Prior(snapshot, anchors, owned)
        settings = old_settings(request)
        if retired:
            settings["example"] = (FIXTURE, [*request["fixture_report"], 0])
        revised = prepare(states, observations, **settings, prior=prior, file_fields=projection)
        if any(revised.fields[name] != original for name, original in baseline.fields.items()):
            raise ValueError("a previously approved field has been reallocated")
        edits = [dict(op="set_requirement_retained", id=baseline.anchors[name], retained=False)
                 for name in retired]
        edits += revised.edits.requests[1:]
        edits += [dict(op="insert", node=dict(kind="requirement", retained=True,
                      statement="Preserve the approved CSV result and language", targets=[revised.function],
                      preserve_result_from=condition)) for condition in conditions]
        return revised, edits

    legacy, v1_edits = candidate(names)
    enhanced, v2_edits = candidate([*names, new_field.name], ("output layout", "file example"))
    field = legacy.fields[new_field.name]
    assert legacy.fields == enhanced.fields and legacy.function == enhanced.function
    with TemporaryDirectory(prefix="report-patch-", dir=workspace) as scratch:
        root = Path(scratch)
        git(root, "clone", "--quiet", "--local", "--no-hardlinks", str(authority), str(root / "base"))
        released = root / "release"
        released.mkdir()
        for command, edits in (("report", v1_edits), ("report-v2", v2_edits)):
            graph, failed, result = trial_revision(binary, root / "base", command, edits)
            if failed:
                raise ValueError(json.dumps(result["diagnostics"])[:1200])
            if len(result["verified_result_equivalence"]) != len(conditions):
                raise ValueError("the retained result conditions were not both verified")
            (graph.parent / command).rename(released / command)
            if command == "report":
                copyfile(graph, released / "report.spg.json")
        hashes = {name: digest(released / name) for name in ("report", "report-v2")}
        record = dict(request=arguments, field=field, declared_bytes=wire_size(arguments),
                      expanded_edits=[len(v1_edits), len(v2_edits)], retained_proofs=2, hashes=hashes)
        released.rename(publication_dir)
        (authority / "built.json").write_text(json.dumps(record) + "\n")
    return dict(artifacts=list(hashes), added_field=field, verified_conditions=2)


def revised_oracle(data):
    code, old = reference(data)
    if code:
        return code, old
    # The old oracle supplies the lexical result. Classify the full record spans
    # independently from the new event and its flags.
    rules = grammar(True)
    mode, pending, count, records = rules.initial, 0, 0, 0
    for pos, byte in enumerate(data):
        mode, bits = rules.transitions[mode][byte]
        if bits & BEGIN:
            pending = pos
        if bits & END:
            count += records > 0 and data[pending:pos + 1] in (b"\n", b"\r\n")
            records += 1
    return 0, old + f"{count}\n".encode()


def grade_revision(work, authority, arm, count):
    legacy = work / "report"
    enhanced = work / "report-v2"
    if arm == "mizume":
        receipt = authority / "built.json"
        if not receipt.exists():
            return dict(status="missing_verified_release")
        legacy, enhanced = (work / "release" / name for name in ("report", "report-v2"))
        record = json.loads(receipt.read_bytes())
        if {p.name: digest(p) for p in (legacy, enhanced) if p.exists()} != record["hashes"]:
            return dict(status="artifact_changed_after_verification")
    else:
        flags = ("--cfg", "report_v2") if arm == "rust" else ("-DREPORT_V2",)
        failed = compile_control(work, arm, legacy) or compile_control(work, arm, enhanced, flags)
        if failed:
            return failed
    latest = evaluate(enhanced, work, count, oracle=revised_oracle, extra=VERIFICATION)
    older = evaluate(legacy, work, count, extra=VERIFICATION)
    return dict(status="pass" if older["status"] == latest["status"] == "pass" else "failed",
                legacy=older, revised=latest)


def revise(args, work, authority, arm):
    if arm == "mizume":
        approve(work, authority)
        detail = ("Use the configured MCP operation extend_report to add the fifth field. "
                  "It publishes the two commands together at release/report and release/report-v2.")
        return codex_trial(args, work, PROMPT + "\n" + detail, "extend_report",
                           ("--serve", args.mizume, work, authority), __spec__.name)
    prepare_lexer(work, arm, blank_events=True)
    guard = "cfg!(report_v2)" if arm == "rust" else "#ifdef REPORT_V2"
    detail = (
        "Edit the existing solution in this workspace. Its two builds are selected with "
        f"{guard}. The same typed lexer additionally provides bit 8 (BLANK_END), set "
        "when a physical blank record completes. The previous event bits are unchanged. "
        "Submit source; the evaluator builds both binaries."
    )
    return codex_trial(args, work, PROMPT + "\n" + detail)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("mizume", type=lambda s: Path(s).resolve())
    parser.add_argument("work", type=Path, nargs="?")
    parser.add_argument("authority", type=Path, nargs="?")
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--arm", action="append", choices=("mizume", "rust", "cpp"))
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--model", default="gpt-6.2-sol")
    parser.add_argument("--seconds", type=int, default=140)
    parser.add_argument("--token-budget", type=int, default=180000)
    parser.add_argument("--repetitions", type=int, default=1)
    parser.add_argument("--case-limit", type=int)
    args = parser.parse_args()
    if args.serve:
        serve(TOOL, lambda arguments: extended(args.mizume, args.work, args.authority, arguments))
        return
    order = Random(70153)
    for repetition in range(args.repetitions):
        arms = list(args.arm or ("mizume", "rust", "cpp"))
        order.shuffle(arms)
        for arm in arms:
            with TemporaryDirectory(prefix=f"mzu-csv-{arm}-") as path, TemporaryDirectory(
                prefix="mzu-csv-approval-"
            ) as approvals:
                work, authority = (Path(p).resolve() for p in (path, approvals))
                initial = launch(args, arm, work)
                original = grade(work, arm, args.case_limit)
                for artifact in ("input", "output"):
                    (work / artifact).unlink(missing_ok=True)
                revision = revised = evidence = None
                if original["status"] == "pass":
                    revision = revise(args, work, authority, arm)
                    revised = grade_revision(work, authority, arm, args.case_limit)
                    if (authority / "built.json").exists():
                        evidence = json.loads((authority / "built.json").read_bytes())
                print(json.dumps(dict(host=platform.platform(), model=args.model, arm=arm,
                    repetition=repetition, construction=initial, original=original,
                    revision=revision, revised=revised, evidence=evidence)), flush=True)


if __name__ == "__main__":
    main()
