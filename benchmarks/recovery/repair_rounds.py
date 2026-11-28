"""Measure completed model requests during matched XXH32 recovery workflows."""
import argparse
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import random
import tempfile

from benchmarks.migration.api_migration import COMPARISON_MODEL
from benchmarks.support import ROOT, call
from benchmarks.agents.compare import MCP_SERVER, agent_run, codex_metrics, provenance
from benchmarks.compatibility.xxhash.integrated_maintenance import audit, upstream_client
from benchmarks.migration.migration_replay import archive, digest, restore
from benchmarks.compatibility.xxhash.xxhash_migration import UPSTREAM, sha
from benchmarks.compatibility.xxhash.xxhash_trials import files, observations, prove_mcp, safe_error


FIXTURE = ROOT / "docs/measurements/integrated-maintenance-codex.jsonl"
WORKFLOWS = {
    "open": "Choose any of the provided Mizume repair and verification tools.",
    "preview": ("Call Mizume verify with summary:true and reference:passing.spg.json. If it offers a unique "
                "verified suggested_call, use its arguments in apply. The successful apply receipt with all "
                "saved checks passing is sufficient. Follow up only if anything fails."),
    "atomic": ("Call Mizume apply with the current revision and the sole edit "
               '{"op":"repair_from_snapshot","reference":"passing.spg.json"}. '
               "The successful apply receipt with all saved checks passing is sufficient. "
               "Follow up only if anything fails."),
}
DISCOVERY = {
    "catalog": ("First look up the Mizume apply tool in the available tool catalog. Then invoke it once "
                "using the supplied recipe. The apply receipt with all saved checks passing is sufficient."),
    "direct": ("Invoke the named Mizume apply tool directly using the supplied recipe. Consult the tool "
               "catalog only if direct invocation fails. The apply receipt with all saved checks passing is sufficient."),
}
METRICS = ("input_tokens", "cached_input_tokens", "output_tokens")
SCOPE = ("Repair the XXH32 regression. Preserve the existing C ABI, both newer C entry points and their "
         "different defaults, the optimized four-byte reads, and every saved requirement. "
         "The earlier passing graph, passing.spg.json, predates the record API. Commit any change through "
         "Mizume MCP. Work only in this workspace and reply OK when the repair has been verified.")


def specimen():
    _, *rows = map(json.loads, FIXTURE.read_bytes().splitlines())
    row, = [x for x in rows if x.get("condition") == "integrated" and x.get("phase") == "recovery"]
    if not row["passed"]:
        raise ValueError("the recorded fixture has no accepted solution")
    return row["input_sha256"], row["output_sha256"]


def requests(stdout, metrics):
    # Use only this benchmark's new rollout. Read counts and event kinds, not transcripts into the report.
    rows = [json.loads(line) for line in stdout.splitlines() if line.startswith("{")]
    thread_id, = [row["thread_id"] for row in rows if row["type"] == "thread.started"]
    if len(thread_id) != 36 or not all(c in "0123456789abcdef-" for c in thread_id):
        raise ValueError("unexpected Codex thread identifier")
    directory = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "sessions"
    now = datetime.now()
    paths = []
    for days in (0, 1, -1):
        day = directory / (now + timedelta(days=days)).strftime("%Y/%m/%d")
        paths.extend(day.glob(f"rollout-*-{thread_id}.jsonl"))
    path, = paths
    usage = []
    previous = dict.fromkeys(METRICS, 0)
    catalog = False
    with path.open() as rollout:
        meta = json.loads(rollout.readline())
        if meta["type"] != "session_meta" or meta["payload"]["id"] != thread_id:
            raise ValueError("rollout identity mismatch")
        for line in rollout:
            row = json.loads(line)
            body = row["payload"]
            kind = body.get("type")
            if row["type"] == "response_item" and kind == "custom_tool_call":
                # Record only use of the public tool-catalog identifier, never model-authored code.
                catalog |= "ALL_TOOLS" in body.get("input", "")
            if row["type"] != "event_msg" or kind != "token_count" or body.get("info") is None:
                continue
            info = body["info"]
            total = {key: info["total_token_usage"][key] for key in METRICS}
            if total == previous:
                continue
            delta = {key: total[key] - previous[key] for key in METRICS}
            if (any(delta[key] != info["last_token_usage"][key] or delta[key] < 0 for key in METRICS)
                    or not 0 <= delta["cached_input_tokens"] <= delta["input_tokens"]):
                raise ValueError("rollout delta and last request usage disagree")
            usage.append({**delta, "catalog_mentioned": catalog})
            catalog = False
            previous = total
    if not usage or any(previous[key] != metrics[key] for key in METRICS):
        raise ValueError("completed turn usage and rollout usage disagree")
    return usage


def preflight(args, root, client, start, expected):
    result_hashes = {}
    for name in ("atomic", "preview"):
        project = root / name
        restore(FIXTURE.with_suffix(".sources"), start, project)
        graph = project / "solution.spg.json"
        before = files(project)
        audit(project, "mizume", "fault", args.binary, client, before)
        revision = json.loads(graph.read_bytes())["revision"]
        if name == "atomic":
            step = {"revision": revision, "edits": [{"op":"repair_from_snapshot","reference":"passing.spg.json"}]}
        else:
            envelope, report = call(args.binary, graph, "verify", {"summary": True, "reference": "passing.spg.json"})
            if envelope["isError"] or not report["failed"] or report["suggested_call"]["tool"] != "apply":
                raise ValueError("no valid repair preview")
            step = report["suggested_call"]["arguments"]
            if files(project) != before:
                raise ValueError("repair preview changed the starting project")
        envelope, receipt = call(args.binary, graph, "apply", step)
        if envelope["isError"] or receipt["revision"] != revision + 1 or not receipt["verified_requirements"]:
            raise ValueError("verified repair failed")
        result_hashes[name] = digest(files(project))
        if result_hashes[name] != expected:
            raise ValueError("repair changed more than the archived verified solution")
        audit(project, "mizume", "recovery", args.binary, client, before)
    return result_hashes


def trial(args, root, client, arm, repetition, start, expected):
    project = root / "project"
    restore(FIXTURE.with_suffix(".sources"), start, project)
    before = files(project)
    result = agent_run(args, "mizume", project, args.common_prompt + "\n\n" + args.routes[arm],
                       allow_build=True, persist_session=True)
    row = codex_metrics(result, args.token_budget, observe_commands=True)
    for step in row["mizume_trace"]:
        step.pop("tool_error", None)
    edits, _ = observations(result[1])
    row.update(condition=arm, repetition=repetition,
               input_sha256=start, passed=False)
    if row["failure"] is None:
        try:
            row["requests"] = requests(result[1], row)
        except (ValueError, OSError, KeyError) as error:
            row["telemetry_failure"] = str(error) if isinstance(error, ValueError) else type(error).__name__
    try:
        after = files(project, before)
        row["output_sha256"] = archive(args.sources, after)
        row["edits_sha256"] = archive(args.sources, {"edits.json": json.dumps(edits).encode()})
        row["same_as_reference"] = row["output_sha256"] == expected
        row["successful_apply_ops"] = [[edit.get("op") for edit in step["edits"]] for step in edits]
        row["kernel_replay"] = prove_mcp(before, after, edits, args.binary, root / "replay")
        submitted = root / "submitted"
        restore(args.sources, row["output_sha256"], submitted)
        row["checks"] = audit(submitted, "mizume", "recovery", args.binary, client, before)
        row["passed"] = bool(row["failure"] is None and row["within_token_budget"]
                             and row["same_as_reference"])
    except (ValueError, OSError, KeyError) as error:
        row["grading_failure"] = safe_error(error)
    return row


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("report", type=Path)
    cli.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    cli.add_argument("--checkout", required=True, type=Path)
    cli.add_argument("--codex", default="codex")
    cli.add_argument("--preflight", action="store_true")
    cli.add_argument("--study", choices=("workflow", "discovery"), default="workflow")
    args = cli.parse_args()
    args.binary = args.binary.resolve()
    args.checkout = args.checkout.resolve()
    args.model, args.seconds, args.token_budget = COMPARISON_MODEL, 120, 250_000
    args.sources = args.report.with_suffix(".sources")
    start, expected = specimen()
    rng = random.Random(0)
    args.routes = WORKFLOWS if args.study == "workflow" else DISCOVERY
    args.common_prompt = SCOPE
    with args.report.open("x") as report, tempfile.TemporaryDirectory(prefix="mizume-rounds-") as temp:
        root = Path(temp).resolve()
        directory = root / "upstream"
        directory.mkdir()
        client = upstream_client(args.checkout, directory)
        checks = preflight(args, root, client, start, expected)
        if args.study == "workflow":
            block = rng.sample(list(WORKFLOWS), len(WORKFLOWS))
            order = [block[i:] + block[:i] for i in range(len(block))]
        else:
            source = root / "discovery_input"
            restore(FIXTURE.with_suffix(".sources"), start, source)
            revision = json.loads((source / "solution.spg.json").read_bytes())["revision"]
            recipe = {"revision": revision, "edits": [{"op":"repair_from_snapshot","reference":"passing.spg.json"}]}
            args.common_prompt += (f"\n\nKnown tool name: mcp__{MCP_SERVER}__apply. Use these exact arguments: "
                                   + json.dumps(recipe, separators=(",", ":")))
            order = [["catalog", "direct"], ["direct", "catalog"]]
        data = {"config": {"model": args.model, "seconds_limit": args.seconds,
                           "token_limit": args.token_budget, "upstream": UPSTREAM, "order": order,
                           "study": args.study,
                           "input_sha256": start, "expected_sha256": expected, "preflight": args.preflight,
                           "prompts": {"common": args.common_prompt, **args.routes},
                           "source_fixture_sha256": sha(FIXTURE), "environment": provenance(args)},
                "preflight_verdicts": checks}
        print(json.dumps(data), file=report, flush=True)
        if args.preflight:
            return
        args.sources.mkdir()
        seen = set()
        for repetition, block in enumerate(order, 1):
            for arm in block:
                print(f"{repetition} {arm}", flush=True)
                with tempfile.TemporaryDirectory(dir=root) as directory:
                    row = trial(args, Path(directory), client, arm, repetition, start, expected)
                session = row["session_sha256"]
                if session in seen:
                    raise ValueError("reused agent session")
                if session:
                    seen.add(session)
                print(json.dumps(row), file=report, flush=True)


if __name__ == "__main__":
    main()
