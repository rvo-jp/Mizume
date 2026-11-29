"""Compare two equivalent authoring operations, including a strong Rust control."""

from argparse import ArgumentParser
from collections import deque
import json
from pathlib import Path
import platform
from random import Random
from shutil import copyfile
from tempfile import TemporaryDirectory

from benchmarks.support import run

from .report_agent_study import (
    PROMPT as BUILD_PROMPT, TOOL as BUILD, codex_trial, compile_control,
    grade, launch, prepare_lexer, read_declaration, serve,
)
from .report_definition import Observation
from .report_definition_cases import csv_machine
from .report_maintenance_study import (
    FIXTURE, PROMPT as REVISE_PROMPT, TOOL as REVISE,
    digest, grade_revision, revise,
)
from .report_recipe import wire_size


SOURCE = Path(__file__).with_name("prepared_report.rs")
EVENTS = {"": 0, "row_begin": 1, "row_end": 2, "quoted_lf": 4, "blank_end": 8}


def compare_events(before, after, exposed):
    """Validate observable transition events and acceptance at every reachable pair."""
    def signature(events):
        return tuple(sorted((name, weight) for name, weight in events if name in exposed))

    root = (0, 0)
    queue = deque([(root, b"")])
    visited = {root}
    while queue:
        (left, right), prefix = queue.popleft()
        result1, finish1 = before.endings[left]
        result2, finish2 = after.endings[right]
        if (result1, signature(finish1)) != (result2, signature(finish2)):
            return prefix
        for byte, (a, b) in enumerate(zip(before.rows[left], after.rows[right], strict=True)):
            if signature(a.events) != signature(b.events):
                return prefix + bytes([byte])
            pair = a.next, b.next
            if pair not in visited:
                visited.add(pair)
                queue.append((pair, prefix + bytes([byte])))
    return None


def packed_rule(rule):
    event, start, after = (EVENTS[name] for name in (rule.event, rule.start, rule.past()))
    if rule.kind == "count":
        expression = f"Observer::Count({event})"
    elif rule.kind == "start":
        expression = f"Observer::LastStart({event}, {start})"
    elif rule.kind == "end":
        expression = f"Observer::LastEnd({event})"
    else:
        raise ValueError("unsupported Rust observer")
    return f"Rule {{ observe: {expression}, after: {after} }}"


def prepared_native(work, observations, *, legacy_fields, extend):
    copyfile(SOURCE, work / "solution.rs")
    prepare_lexer(work, "rust", blank_events=extend)
    emit = ",\n".join(packed_rule(rule) for rule in observations)
    fields = (
        f"const RULES: [Rule; {len(observations)}] = [{emit}];\n"
        f"#[cfg(not(report_v2))] const FIELD_COUNT: usize = {legacy_fields};\n"
        "#[cfg(report_v2)] const FIELD_COUNT: usize = RULES.len();\n"
    )
    (work / "declared_rules.rs").write_text(fields)
    for name in (("report", "report-v2") if extend else ("report",)):
        flags = ("--cfg", "report_v2") if name == "report-v2" else ()
        failed = compile_control(work, "rust", work / name, flags)
        if failed:
            raise ValueError(failed["diagnostics"])


def smoke(executable, root, expected):
    path, out = (root / name for name in ("public-input", "public-output"))
    path.write_bytes(FIXTURE)
    status, _, _, _ = run([executable, path, out], root, 6)
    if status != 0 or tuple(map(int, out.read_text().splitlines())) != tuple(expected):
        raise ValueError("the claimed result for the public fixture differs from the built executable")


def rust_build(workspace, authority, request):
    publication = workspace / "published"
    if publication.exists():
        raise ValueError("a report is already published")
    observations, expected = read_declaration(request)
    with TemporaryDirectory(prefix="report-rust-", dir=workspace) as tmp:
        root = Path(tmp)
        output = root / "publication"
        output.mkdir()
        prepared_native(output, observations, legacy_fields=len(observations), extend=False)
        smoke(output / "report", root, expected)
        facts = dict(request=request, runtime_sha256=digest(SOURCE), artifact_sha256=digest(output / "report"),
                     artifact="published/report", declared_bytes=wire_size(request))
        (authority / "construction.json").write_text(json.dumps(facts) + "\n")
        (output / "submitted.json").write_text(json.dumps(facts) + "\n")
        output.rename(publication)
    return dict(artifact="published/report", verified_examples=1)


def rust_revise(workspace, authority, request):
    publication = workspace / "release"
    if publication.exists():
        raise ValueError("an extended report is already published")
    old = json.loads((authority / "construction.json").read_bytes())
    observations, expected = read_declaration(old["request"])
    if digest(SOURCE) != old["runtime_sha256"]:
        raise ValueError("the trusted Rust runner has changed since approval")
    event, after = request["event"], request["after"]
    if event not in ("row_end", "quoted_lf", "blank_end") or after not in ("row_end", "blank_end", ""):
        raise ValueError("select one of the advertised event and prerequisite combinations")
    relevant = {name for rule in observations for name in (rule.start, rule.event, rule.past()) if name}
    counterexample = compare_events(csv_machine(), csv_machine(observe_blank=True), relevant)
    if counterexample is not None:
        raise ValueError(f"the event interface changed on {counterexample.hex()}")
    latest = Observation("empty_data_records", "count", event, after=after)
    with TemporaryDirectory(prefix="report-rust-", dir=workspace) as tmp:
        root = Path(tmp)
        output = root / "release"
        output.mkdir()
        prepared_native(output, (*observations, latest), legacy_fields=len(observations), extend=True)
        smoke(output / "report", root, expected)
        smoke(output / "report-v2", root, [*expected, 0])
        hashes = {name: digest(output / name) for name in ("report", "report-v2")}
        receipt = dict(request=request, declared_bytes=wire_size(request), hashes=hashes,
                       verified_observations=len(observations), retained_lexer=True)
        (authority / "built.json").write_text(json.dumps(receipt) + "\n")
        output.rename(publication)
    return dict(artifacts=list(hashes), added_field=latest.name, verified_conditions=2)


def rust_agent(args, work, authority, *, maintenance):
    tool = REVISE if maintenance else BUILD
    prompt = REVISE_PROMPT if maintenance else BUILD_PROMPT
    instruction = (
        f"Use the configured {tool['name']} tool to publish the report with the prepared Rust library. "
        "Supply observation declarations. The tool compiles and tests the native artifacts."
    )
    return codex_trial(args, work, prompt + "\n" + instruction, tool["name"],
                       ("--serve", "revise" if maintenance else "build", work, authority),
                       __spec__.name, server_name="report_builder")


def sample(args, arm, work, authority):
    mizume = arm == "mizume"
    baseline = launch(args, "mizume", work) if mizume else rust_agent(args, work, authority, maintenance=False)
    if not mizume and (authority / "construction.json").exists():
        receipt = json.loads((authority / "construction.json").read_bytes())
        binary = work / receipt["artifact"]
        if not binary.exists() or digest(binary) != receipt["artifact_sha256"]:
            return dict(construction=baseline, original=dict(status="artifact_changed_after_verification"))
    # Both registered authoring services produce the same submitted-artifact format.
    initial = grade(work, "mizume", args.case_limit)
    for file in ("input", "output"):
        (work / file).unlink(missing_ok=True)
    result = dict(construction=baseline, original=initial, revision=None, revised=None)
    if initial["status"] == "pass":
        if mizume:
            result["revision"] = revise(args, work, authority, "mizume")
            result["revised"] = grade_revision(work, authority, "mizume", args.case_limit)
        else:
            result["revision"] = rust_agent(args, work, authority, maintenance=True)
            result["revised"] = grade_revision(work, authority, "mizume", args.case_limit)
        if (authority / "built.json").exists():
            result["evidence"] = json.loads((authority / "built.json").read_bytes())
    return result


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler_or_workspace", type=Path)
    parser.add_argument("--serve", choices=("build", "revise"))
    parser.add_argument("authority", type=Path, nargs="?")
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--model", default="gpt-6.2-sol")
    parser.add_argument("--seconds", type=int, default=140)
    parser.add_argument("--token-budget", type=int, default=180000)
    parser.add_argument("--repetitions", type=int, default=1)
    parser.add_argument("--case-limit", type=int)
    parser.add_argument("--disable-shell-tool", action="store_true")
    args = parser.parse_args()
    if args.serve:
        if args.authority is None:
            parser.error("provide the approval directory for the authoring service")
        control, tool = (rust_build, BUILD) if args.serve == "build" else (rust_revise, REVISE)
        serve(tool, lambda payload: control(args.compiler_or_workspace, args.authority, payload))
        return
    args.mizume = args.compiler_or_workspace.resolve()
    rng = Random(643537)
    for repetition in range(args.repetitions):
        arms = ["mizume", "declared_rust"]
        rng.shuffle(arms)
        for arm in arms:
            with TemporaryDirectory(prefix=f"mzu-csv-{arm}-") as workspace, TemporaryDirectory(
                prefix="mzu-csv-approval-"
            ) as approval:
                result = sample(args, arm, Path(workspace).resolve(), Path(approval).resolve())
                print(json.dumps(dict(host=platform.platform(), model=args.model, arm=arm,
                                      repetition=repetition, shell_disabled=args.disable_shell_tool,
                                      **result)), flush=True)


if __name__ == "__main__":
    main()
