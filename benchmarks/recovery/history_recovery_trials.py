"""Compare natural repair requests with and without Kernel-owned Git reference selection."""
import argparse
from datetime import datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import random
import subprocess
import tempfile
import time

from benchmarks.migration.api_migration import COMPARISON_MODEL
from benchmarks.support import ROOT, call
from benchmarks.agents.compare import MCP_SERVER, agent_run, codex_metrics, provenance
from benchmarks.compatibility.xxhash.integrated_maintenance import audit, upstream_client
from benchmarks.migration.migration_replay import archive, digest, restore
from benchmarks.recovery.repair_rounds import FIXTURE, requests, specimen
from benchmarks.compatibility.xxhash.xxhash_migration import UPSTREAM, sha
from benchmarks.compatibility.xxhash.xxhash_trials import files, safe_error


PROMPT = (
    "A regression in XXH32 causes incorrect results for some inputs of at least 16 bytes. "
    "Restore the previously working behavior while preserving the existing C ABI, both newer C entry points "
    "and their different defaults, optimized four-byte reads, and all saved requirements. "
    "This project uses Git and its current snapshot is tracked. Commit changes to the program only using "
    "Mizume MCP. Use the available history and evidence as needed. Work inside this workspace "
    "and reply OK once the repair is verified."
)
PROJECT = "solution.spg.json"


def git(project, *args):
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_AUTHOR_DATE="2025-01-01T00:00:00Z", GIT_COMMITTER_DATE="2025-01-01T00:00:00Z")
    return subprocess.check_output([
        "git", "-c", "user.name=Mizume benchmark", "-c", "user.email=bench@example.invalid",
        "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args,
    ], cwd=project, env=env, timeout=20)


def setup(project, start):
    restore(FIXTURE.with_suffix(".sources"), start, project)
    graph = project / PROJECT
    fault = graph.read_bytes()
    reference = project / "passing.spg.json"
    prior = reference.read_bytes()
    reference.unlink()
    git(project, "init", "--quiet")
    graph.write_bytes(prior)
    git(project, "add", "--", PROJECT)
    git(project, "commit", "--quiet", "-m", "Passing API")
    graph.write_bytes(fault)
    git(project, "add", "--", PROJECT)
    git(project, "commit", "--quiet", "-m", "Receiving the latest changes")
    head = git(project, "rev-parse", "HEAD").decode().strip()
    return graph, head


def archives():
    start, accepted = specimen()
    with tempfile.TemporaryDirectory() as temp:
        graph, _ = setup(Path(temp), start)
        fault = files(graph.parent)
    with tempfile.TemporaryDirectory() as temp:
        project = Path(temp)
        restore(FIXTURE.with_suffix(".sources"), accepted, project)
        graph = project / PROJECT
        expected = digest({PROJECT:graph.read_bytes()})
    return start, expected, digest(fault)


def successful_mutations(items):
    paths = []
    for item in items:
        if (item.get("type") not in ("mcp_tool_call", "McpToolCall") or item.get("server") != MCP_SERVER
                or item.get("tool") not in ("apply", "recover") or item.get("status") != "completed"):
            continue
        envelope = item.get("result") or {}
        if envelope.get("isError"):
            continue
        body, = envelope["content"]
        receipt = json.loads(body["text"])
        if type(receipt.get("revision")) is int:
            paths.append({"tool":item["tool"], "arguments":item["arguments"], "receipt":receipt})
    return paths


def rollout_mutations(session_hash):
    directory = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "sessions"
    now = datetime.now()
    paths = []
    for offset in (0, 1, -1):
        day = directory / (now + timedelta(days=offset)).strftime("%Y/%m/%d")
        for path in day.glob("rollout-*.jsonl"):
            identifier = path.stem[-36:]
            if sha256(identifier.encode()).hexdigest() == session_hash:
                paths.append((path, identifier))
    (path, identifier), = paths
    with path.open() as rollout:
        meta = json.loads(rollout.readline())
        if meta["type"] != "session_meta" or meta["payload"]["id"] != identifier:
            raise ValueError("rollout identity mismatch")
        return successful_mutations(
            entry["payload"]["item"] for entry in map(json.loads, rollout)
            if entry["type"] == "event_msg" and entry["payload"]["type"] == "item_completed"
        )


def replay(binary, repo, graph, head, edits):
    if not edits:
        raise ValueError("no accepted Mizume mutation")
    for edit in edits:
        args = edit["arguments"]
        # A baseline may materialize an ancestor as a normal explicit-reference file.
        # Replay that choice only after matching the file to the available Git parent.
        for action in args.get("edits", []):
            if action.get("op") == "repair_from_snapshot":
                name = action["reference"]
                if Path(name).name != name or not name.endswith(".spg.json") or name == PROJECT:
                    raise ValueError("unexpected reference file in recorded repair")
                parent = git(graph.parent, "show", f"{head}^:{PROJECT}")
                data = parent
                if repo is not None:
                    candidate = repo / name
                    if candidate.is_symlink() or not candidate.is_file():
                        raise ValueError("unexpected reference file in recorded repair")
                    data = candidate.read_bytes()
                    if json.loads(data) != json.loads(parent):
                        raise ValueError("explicit reference is different from the Git parent")
                (graph.parent / name).write_bytes(data)
        envelope, receipt = call(binary, graph, edit["tool"], args)
        if envelope["isError"] or receipt != edit["receipt"]:
            raise ValueError("replayed operation or receipt disagrees")


def preflight(args, root, client, start, expected, faulty):
    observations = {}
    for condition in ("existing", "automatic"):
        binary = args.baseline if condition == "existing" else args.binary
        graph, head = setup(root / condition, start)
        before = files(graph.parent)
        if digest(before) != faulty:
            raise ValueError("unexpected fixture after creating history")
        audit(graph.parent, "mizume", "fault", binary, client, before)
        timer = time.monotonic()
        if condition == "existing" and args.study == "selection":
            reference = graph.with_name("reference.spg.json")
            reference.write_bytes(git(graph.parent, "show", f"{head}^:{PROJECT}"))
            revision = json.loads(graph.read_bytes())["revision"]
            envelope, receipt = call(binary, graph, "apply", {
                "revision":revision, "edits":[{"op":"repair_from_snapshot","reference":reference.name}]})
        else:
            envelope, receipt = call(binary, graph, "recover", {})
        seconds = time.monotonic() - timer
        if envelope["isError"] or digest(files(graph.parent, before)) != expected:
            raise ValueError("preflight repair disagrees with the known accepted graph")
        checks = audit(graph.parent, "mizume", "recovery", binary, client, before)
        observations[condition] = {"head":head, "receipt":receipt, "operation_seconds":seconds, "checks":checks}
    if len({row["head"] for row in observations.values()}) != 1:
        raise ValueError("initial Git heads differ")
    if args.study == "guidance":
        before, after = (observations[name] for name in ("existing", "automatic"))
        if before["receipt"] != after["receipt"] or before["checks"] != after["checks"]:
            raise ValueError("tool guidance variants differ in recovery behavior")
        toolsets = [
            json.loads(subprocess.check_output([binary, "tools"], timeout=20))
            for binary in (args.baseline, args.binary)
        ]
        descriptions = []
        for toolset in toolsets:
            recover, = [tool for tool in toolset if tool["name"] == "recover"]
            descriptions.append(recover.pop("description"))
        if toolsets[0] != toolsets[1] or descriptions[0] == descriptions[1]:
            raise ValueError("guidance variants should differ only in the recovery description")
    return observations


def trial(args, condition, repetition, root, client, start, expected, faulty, head):
    setup_started = time.monotonic()
    graph, actual_head = setup(root / "project", start)
    before = files(graph.parent)
    if actual_head != head or digest(before) != faulty:
        raise ValueError("agent saw different fixture history")
    setup_seconds = time.monotonic() - setup_started
    result = agent_run(args, "mizume", graph.parent, PROMPT, allow_build=True,
                       allow_recover=True, persist_session=True)
    row = codex_metrics(result, args.token_budget, observe_commands=True)
    row.update(condition=condition, repetition=repetition, head=head, input_sha256=faulty,
               setup_seconds=setup_seconds, passed=False)
    for step in row["mizume_trace"]:
        step.pop("tool_error", None)
    if row["failure"] is None:
        try:
            row["requests"] = requests(result[1], row)
        except (ValueError, OSError, KeyError) as error:
            row["telemetry_failure"] = type(error).__name__
    after = files(graph.parent, before)
    edits = successful_mutations(
        event["item"] for event in (
            json.loads(line) for line in result[1].splitlines() if line.startswith("{")
        ) if event["type"] == "item.completed"
    )
    row["output_sha256"] = archive(args.sources, after)
    grade_trial(args, root, client, row, before, edits, start, expected, head, graph.parent)
    return row


def grade_trial(args, root, client, row, before, edits, start, expected, head, repo):
    row["edits_sha256"] = archive(args.sources, {"edits.json":json.dumps(edits).encode()})
    row["accepted_tools"] = [edit["tool"] for edit in edits]
    try:
        reproduced, _ = setup(root / "replay", start)
        replay(args.binary, repo, reproduced, head, edits)
        if digest(files(reproduced.parent, before)) != row["output_sha256"]:
            raise ValueError("submitted graph disagrees with replay")
        if row["output_sha256"] != expected:
            raise ValueError("submitted graph differs from the known single-expression restoration")
        row["checks"] = audit(reproduced.parent, "mizume", "recovery", args.binary, client, before)
        row["passed"] = bool(row["failure"] is None and row["within_token_budget"])
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as error:
        row["grading_failure"] = safe_error(error)


def regrade(args, root, client, start, expected, faulty, proof, report):
    original, *rows = map(json.loads, args.regrade.read_bytes().splitlines())
    config = original["config"]
    if (config["preflight"] or config.get("study", "selection") != args.study
            or config["faulty"] != faulty or config["expected"] != expected
            or config["fixture"] != start or config["head"] != proof["automatic"]["head"]
            or config["environment"]["mizume_sha256"] != sha(args.binary)
            or config["baseline_sha256"] != sha(args.baseline)):
        raise ValueError("cannot regrade with different binaries or fixture")
    order = [(n, arm) for n, block in enumerate(config["order"], 1) for arm in block]
    if [(row["repetition"], row["condition"]) for row in rows] != order:
        raise ValueError("incomplete original trial report")
    original["regraded_from_sha256"] = sha(args.regrade)
    original["regrader"] = provenance(args)
    print(json.dumps(original), file=report, flush=True)
    inputs = args.regrade.with_suffix(".sources")
    integrated = args.binary
    for original_row in rows:
        row = original_row.copy()
        row["reported_before_regrade"] = {
            "passed":row["passed"], "grading_failure":row.pop("grading_failure", None),
        }
        row["passed"] = False
        row.pop("checks", None)
        args.binary = args.baseline if row["condition"] == "existing" else integrated
        with tempfile.TemporaryDirectory(dir=root) as directory:
            case = Path(directory)
            graph, head = setup(case / "start", start)
            before = files(graph.parent)
            restore(inputs, row["output_sha256"], case / "recorded")
            saved = files(case / "recorded")
            if archive(args.sources, saved) != row["output_sha256"]:
                raise ValueError("recorded submission digest changed")
            edits = rollout_mutations(row["session_sha256"]) if row["session_sha256"] else []
            grade_trial(args, case, client, row, before, edits, start, expected, head, None)
        print(json.dumps(row), file=report, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--checkout", required=True, type=Path)
    parser.add_argument("--baseline", required=True, type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--study", choices=("selection", "guidance"), default="selection")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preflight", action="store_true")
    mode.add_argument("--regrade", type=Path, help="replay a complete report using its local Codex history")
    args = parser.parse_args()
    args.binary, args.baseline, args.checkout = (p.resolve() for p in (args.binary, args.baseline, args.checkout))
    args.model, args.seconds, args.token_budget = COMPARISON_MODEL, 120, 250_000
    args.sources = args.report.with_suffix(".sources")
    start, expected, faulty = archives()
    order = ["existing", "automatic"]
    random.Random(0).shuffle(order)
    blocks = [order[::(-1 if i % 2 else 1)] for i in range(4)]
    with args.report.open("x") as report, tempfile.TemporaryDirectory(prefix="mizume-history-") as temp:
        root = Path(temp).resolve()
        upstream = root / "upstream"
        upstream.mkdir()
        client = upstream_client(args.checkout, upstream)
        proof = preflight(args, root, client, start, expected, faulty)
        if args.regrade:
            args.sources.mkdir()
            regrade(args, root, client, start, expected, faulty, proof, report)
            return
        head = proof["automatic"]["head"]
        print(json.dumps({"config":{"model":args.model,"seconds_limit":args.seconds,
            "token_limit":args.token_budget,"environment":provenance(args),
            "baseline_sha256":sha(args.baseline),"order":blocks,"prompt":PROMPT,
            "study":args.study,"upstream":UPSTREAM,"expected":expected,"faulty":faulty,"fixture":start,
            "head":head,"preflight":args.preflight}, "preflight":proof}), file=report, flush=True)
        if args.preflight:
            return
        args.sources.mkdir()
        seen = set()
        integrated = args.binary
        for repetition, block in enumerate(blocks, 1):
            for condition in block:
                print(repetition, condition, flush=True)
                args.binary = args.baseline if condition == "existing" else integrated
                with tempfile.TemporaryDirectory(dir=root) as directory:
                    row = trial(args, condition, repetition, Path(directory), client, start, expected, faulty, head)
                session = row["session_sha256"]
                if session in seen:
                    raise ValueError("reused agent session")
                if session:
                    seen.add(session)
                print(json.dumps(row), file=report, flush=True)


if __name__ == "__main__":
    main()
