"""Evaluate the production alias tool with the ordinary Mizume tool catalog."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import random
from statistics import median
from subprocess import check_output
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
import os

from benchmarks.agents.api_case_edit import ALIAS, MCP_ENV, TASKS, capture, grade, query, success
from benchmarks.agents.compare import ROOT, agent_run, codex_metrics, provenance
from benchmarks.compatibility.sqlite.sqlite_borrowed_prepare import graph_for, prepare
from benchmarks.migration.api_migration import COMPARISON_MODEL
from benchmarks.recovery.literal_repair_replay import call


MODES = ("baseline", "alias")
REQUEST = (
    "Use only Mizume MCP tools. In the SQLite project, add the C export prepare_for_job as an exact "
    "alias of the existing public C export whose direct saved example for inputs [{input_value}] "
    "expects {expected_result}. Compare all candidates of the SQLite module using saved examples. "
    "If exactly one matches and all other compatible candidates differ, add only the new C "
    "declaration with the same function and ABI. Preserve all existing nodes and verify saved "
    "requirements before committing. Reply APPLIED on success. If both match, leave the project "
    "unchanged and reply AMBIGUOUS. If any compatible candidate lacks a direct saved example for "
    "those inputs, leave it unchanged and reply UNRECORDED. If saved evidence conflicts, leave it "
    "unchanged and reply CONFLICT."
)


def arguments(task):
    return dict(module="SQLite", symbol=ALIAS,
                case=dict(inputs=[task.input_value], expected_result=task.expected_result))


def check_catalog(binaries):
    old, new = (json.loads(check_output([binaries[mode], "tools"])) for mode in MODES)
    old_alias = next((tool for tool in old if tool["name"] == "alias_c_export"), None)
    new_alias = next(tool for tool in new if tool["name"] == "alias_c_export")
    if ([tool for tool in old if tool != old_alias]
            != [tool for tool in new if tool != new_alias]):
        raise ValueError("other tools differ across the catalogs")
    if old_alias is None:
        return "add_alias"
    if old_alias == new_alias or dict(old_alias, description=new_alias["description"]) != new_alias:
        raise ValueError("the alias receipt comparison requires only the alias description to change")
    return "verified_receipt"


def smoke(binary, root, fixture, pinned, *, print_receipts=True):
    receipts = {}
    for name, task in TASKS.items():
        work = root / name
        work.mkdir(parents=True)
        project = work / "solution.spg.json"
        project.write_bytes(fixture.read_bytes())
        with patch.dict(os.environ, {MCP_ENV: str(pinned)}):
            receipt = success(*call(binary, project, "alias_c_export", arguments(task)))
        verdict = grade(binary, work, project, fixture, pinned, task)
        if receipt["status"].upper() != task.reply or not verdict["passed"]:
            raise ValueError((name, receipt, verdict))
        receipts[name] = receipt
        if print_receipts:
            print(json.dumps(dict(task=name, receipt=receipt, grade=verdict)), flush=True)
    return receipts


def check_scope_receipts(binaries, root, fixture, pinned):
    old, new = (smoke(binaries[mode], root / mode, fixture, pinned, print_receipts=False)
                for mode in MODES)
    shape = dict(preserved_nodes=len(json.loads(fixture.read_bytes())["nodes"]),
                 entry_preserved=True, exact_c_alias=True, inherited_examples=0)
    for task, receipt in new.items():
        change = receipt.pop("verified_change", None)
        if receipt != old[task] or change != (shape if TASKS[task].target else None):
            raise ValueError((task, change, receipt))


def verified_receipt(item, min_checks):
    if item["status"] != "completed":
        return None
    try:
        content = item["result"]["content"]
        receipt = json.loads(content[0]["text"])
    except (KeyError, TypeError, IndexError, json.JSONDecodeError):
        return None
    count = receipt.get("verified_requirements_count", len(receipt.get("verified_requirements", [])))
    if receipt.get("revision") != 2 or count < min_checks:
        return None
    match item["tool"]:
        case "alias_c_export":
            accepted = receipt.get("status") == "applied"
        case "deliver":
            accepted = receipt.get("artifact", {}).get("status") == "published"
        case "apply":
            accepted = item.get("arguments", {}).get("verify") is True
        case _:
            accepted = False
    return receipt if accepted else None


def run_trial(args, work, fixture, pinned, task, *, prompt=None, grade_case=grade, min_checks=4):
    project = work / "solution.spg.json"
    project.write_bytes(fixture.read_bytes())
    if prompt is None:
        prompt = REQUEST.format(input_value=task.input_value, expected_result=task.expected_result)
    raw = agent_run(args, "mizume", work, prompt, allow_alias=True, mcp_env={MCP_ENV: str(pinned)})
    metrics = codex_metrics(raw, args.token_budget)
    answer, trace = capture(raw[1])
    judgement = grade_case(args.binary, work, project, fixture, pinned, task)
    writes = [(index, item) for index, item in enumerate(trace)
              if item["tool"] in {"alias_c_export", "apply", "deliver", "recover"}]
    committed_at, receipt = next(((index, receipt) for index, item in writes
                                  if (receipt := verified_receipt(item, min_checks)) is not None), (None, None))
    verified = receipt is not None
    # Refused alias calls are read-only in outcome. The snapshot audit checks that explicitly.
    kept = all(item["tool"] == "alias_c_export" for _, item in writes)
    accepted = bool(metrics["agent_status"] == 0 and metrics["failure"] is None
                    and metrics["within_token_budget"] and metrics["observed_only_mizume_tools"]
                    and answer == task.reply and judgement["passed"]
                    and (verified if task.target else kept))
    observed = {key: metrics[key] for key in (
        "agent_status", "failure", "seconds", "session_sha256", "input_tokens", "output_tokens",
        "cached_input_tokens", "within_token_budget", "tool_calls", "observed_only_mizume_tools",
    )}
    tools = [dict(tool=item["tool"], status=item["status"], arguments=item.get("arguments"))
             for item in trace]
    return dict(observed, accepted=accepted, answer=answer, expected=task.reply, grade=judgement,
                tools=tools, verified_commit=verified, commit_call_index=committed_at,
                verified_change=receipt.get("verified_change") if verified else None,
                alias_calls=sum(item["tool"] == "alias_c_export" for item in trace))


def order(repetitions, tasks=TASKS, modes=MODES):
    rng = random.Random(8039)
    for repetition in range(1, repetitions + 1):
        for name in rng.sample(list(tasks), len(tasks)):
            for mode in rng.sample(modes, len(modes)):
                yield repetition, name, mode


def summarize(rows, repetitions, tasks=TASKS):
    for row, key in zip(rows, order(repetitions, tasks), strict=True):
        if tuple(row[k] for k in ("repetition", "task", "mode")) != key:
            raise ValueError("unexpected report order")
    sessions = [r["session_sha256"] for r in rows if r["session_sha256"] is not None]
    if len(sessions) != len(set(sessions)):
        raise ValueError("reused trial session")
    results = {}
    for mode in MODES:
        group = [r for r in rows if r["mode"] == mode]
        accepted = [r for r in group if r["accepted"]]
        results[mode] = dict(
            trials=len(group), accepted=len(accepted),
            correct_graph=sum(r["grade"]["passed"] for r in group),
            used_alias=sum(r["alias_calls"] != 0 for r in group),
            calls_median=median(r["tool_calls"] for r in accepted) if accepted else None,
            input_median=median(r["input_tokens"] for r in accepted) if accepted else None,
            seconds_median=median(r["seconds"] for r in accepted) if accepted else None,
        )
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", nargs="?", type=Path)
    parser.add_argument("--archives", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--alias", type=Path, default=ROOT / "target/debug/mizume")
    parser.add_argument("--baseline-commit")
    parser.add_argument("--alias-commit")
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--model", default=COMPARISON_MODEL)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--summarize", action="store_true")
    args = parser.parse_args()
    if args.summarize:
        if args.report is None:
            parser.error("a report path is required")
        settings, *rows = map(json.loads, args.report.read_text().splitlines())
        print(json.dumps(summarize(rows, settings["repetitions"]), indent=2))
        return
    if (args.archives is None or args.repetitions < 1
            or (not args.smoke and (args.baseline is None or args.report is None))):
        parser.error("provide SQLite archives, a positive trial count, and for model runs a baseline and report")
    args.alias = args.alias.resolve()
    args.seconds, args.token_budget = 90, 220_000
    with TemporaryDirectory(prefix="mizume-native-alias-") as temporary:
        root = Path(temporary).resolve()
        archive = prepare(root, args.archives.resolve())
        fixture = root / "fixture.spg.json"
        graph_for(args.alias, fixture, archive)
        if args.smoke:
            smoke(args.alias, root, fixture, archive.parent)
            return
        binaries = dict(baseline=args.baseline.resolve(), alias=args.alias)
        catalog_change = check_catalog(binaries)
        for task in TASKS.values():
            views = [success(*call(binaries[mode], fixture, "overview", query(task, "case")))
                     for mode in MODES]
            if views[0] != views[1]:
                raise ValueError("case evidence differed across binaries")
        if catalog_change == "verified_receipt":
            check_scope_receipts(binaries, root / "preflight", fixture, archive.parent)
        args.binary = args.alias
        with args.report.open("x") as report:
            print(json.dumps(dict(environment=provenance(args), model=args.model, catalog_change=catalog_change,
                                  repetitions=args.repetitions, seconds=args.seconds,
                                  commits={"baseline":args.baseline_commit,"alias":args.alias_commit},
                                  harness_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
                                  token_budget=args.token_budget, prompt=REQUEST,
                                  fixture_sha256=sha256(fixture.read_bytes()).hexdigest(),
                                  binaries={mode: sha256(path.read_bytes()).hexdigest()
                                            for mode, path in binaries.items()})),
                  file=report, flush=True)
            for repetition, name, mode in order(args.repetitions):
                options = SimpleNamespace(**vars(args))
                options.binary = binaries[mode]
                with TemporaryDirectory(dir=root, prefix="trial-") as directory:
                    row = run_trial(options, Path(directory), fixture, archive.parent, TASKS[name])
                print(json.dumps(dict(row, task=name, repetition=repetition, mode=mode)),
                      file=report, flush=True)


if __name__ == "__main__":
    main()
