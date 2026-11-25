"""Compare natural repair requests with and without Kernel-owned Git reference selection."""
import argparse
import json
import os
from pathlib import Path
import random
import subprocess
import tempfile
import time

from api_migration import COMPARISON_MODEL, ROOT
from compare import agent_run, codex_metrics, provenance
from integrated_maintenance import audit, upstream_client
from literal_repair_replay import call
from migration_replay import archive, digest, restore
from repair_rounds import FIXTURE, requests, specimen
from xxhash_migration import UPSTREAM, sha
from xxhash_trials import files, safe_error


PROMPT = (
    "A regression in XXH32 causes incorrect results for some inputs of at least 16 bytes. "
    "Restore the previously working behavior while preserving the existing C ABI, both newer C entry points "
    "and their different defaults, optimized four-byte reads, and all saved requirements. "
    "This project uses Git and its current snapshot is tracked. Commit changes to the program only using "
    "Coctra MCP. Use the available history and evidence as needed. Work inside this workspace "
    "and reply OK once the repair is verified."
)
PROJECT = "solution.spg.json"


def git(project, *args):
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_AUTHOR_DATE="2025-01-01T00:00:00Z", GIT_COMMITTER_DATE="2025-01-01T00:00:00Z")
    return subprocess.check_output([
        "git", "-c", "user.name=Coctra benchmark", "-c", "user.email=bench@example.invalid",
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


def successful_mutations(stdout):
    paths = []
    for line in stdout.splitlines():
        if not line.startswith("{"):
            continue
        row = json.loads(line)
        if row["type"] != "item.completed":
            continue
        item = row["item"]
        if (item.get("type") != "mcp_tool_call" or item.get("server") != "coctra"
                or item.get("tool") not in ("apply", "recover") or item.get("status") != "completed"):
            continue
        envelope = item.get("result") or {}
        if envelope.get("isError") is not False:
            continue
        body, = envelope["content"]
        receipt = json.loads(body["text"])
        if type(receipt.get("revision")) is int:
            paths.append({"tool":item["tool"], "arguments":item["arguments"], "receipt":receipt})
    return paths


def replay(binary, repo, graph, head, edits):
    if not edits:
        raise ValueError("no accepted Coctra mutation")
    for edit in edits:
        args = edit["arguments"]
        # A baseline may materialize an ancestor as a normal explicit-reference file.
        # Replay that choice only after matching the file to the available Git parent.
        for action in args.get("edits", []):
            if action.get("op") == "repair_from_snapshot":
                name = action["reference"]
                candidate = repo / name
                if (Path(name).name != name or not name.endswith(".spg.json")
                        or candidate.is_symlink() or not candidate.is_file()):
                    raise ValueError("unexpected reference file in recorded repair")
                data = candidate.read_bytes()
                parent = git(graph.parent, "show", f"{head}^:{PROJECT}")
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
        audit(graph.parent, "coctra", "fault", binary, client, before)
        timer = time.monotonic()
        if condition == "existing":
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
        checks = audit(graph.parent, "coctra", "recovery", binary, client, before)
        observations[condition] = {"head":head, "receipt":receipt, "operation_seconds":seconds, "checks":checks}
    if len({row["head"] for row in observations.values()}) != 1:
        raise ValueError("initial Git heads differ")
    return observations


def trial(args, condition, repetition, root, client, start, expected, faulty, head):
    setup_started = time.monotonic()
    graph, actual_head = setup(root / "project", start)
    before = files(graph.parent)
    if actual_head != head or digest(before) != faulty:
        raise ValueError("agent saw different fixture history")
    setup_seconds = time.monotonic() - setup_started
    result = agent_run(args, "coctra", graph.parent, PROMPT, allow_build=True,
                       allow_recover=True, persist_session=True)
    row = codex_metrics(result, args.token_budget, observe_commands=True)
    row.update(condition=condition, repetition=repetition, head=head, input_sha256=faulty,
               setup_seconds=setup_seconds, passed=False)
    for step in row["coctra_trace"]:
        step.pop("tool_error", None)
    if row["failure"] is None:
        try:
            row["requests"] = requests(result[1], row)
        except (ValueError, OSError, KeyError) as error:
            row["telemetry_failure"] = type(error).__name__
    after = files(graph.parent, before)
    edits = successful_mutations(result[1])
    row["output_sha256"] = archive(args.sources, after)
    row["edits_sha256"] = archive(args.sources, {"edits.json":json.dumps(edits).encode()})
    row["accepted_tools"] = [edit["tool"] for edit in edits]
    try:
        reproduced, _ = setup(root / "replay", start)
        replay(args.binary, graph.parent, reproduced, head, edits)
        if digest(files(reproduced.parent, before)) != row["output_sha256"]:
            raise ValueError("submitted graph disagrees with replay")
        if row["output_sha256"] != expected:
            raise ValueError("submitted graph differs from the known single-expression restoration")
        row["checks"] = audit(reproduced.parent, "coctra", "recovery", args.binary, client, before)
        row["passed"] = bool(row["failure"] is None and row["within_token_budget"])
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as error:
        row["grading_failure"] = safe_error(error)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--checkout", required=True, type=Path)
    parser.add_argument("--baseline", required=True, type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/coctra")
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--preflight", action="store_true")
    args = parser.parse_args()
    args.binary, args.baseline, args.checkout = (p.resolve() for p in (args.binary, args.baseline, args.checkout))
    args.model, args.seconds, args.token_budget = COMPARISON_MODEL, 120, 250_000
    args.sources = args.report.with_suffix(".sources")
    start, expected, faulty = archives()
    order = ["existing", "automatic"]
    random.Random(0).shuffle(order)
    blocks = [order[::(-1 if i % 2 else 1)] for i in range(4)]
    with args.report.open("x") as report, tempfile.TemporaryDirectory(prefix="coctra-history-") as temp:
        root = Path(temp).resolve()
        upstream = root / "upstream"
        upstream.mkdir()
        client = upstream_client(args.checkout, upstream)
        proof = preflight(args, root, client, start, expected, faulty)
        head = proof["automatic"]["head"]
        print(json.dumps({"config":{"model":args.model,"seconds_limit":args.seconds,
            "token_limit":args.token_budget,"environment":provenance(args),
            "baseline_sha256":sha(args.baseline),"order":blocks,"prompt":PROMPT,
            "upstream":UPSTREAM,"expected":expected,"faulty":faulty,"fixture":start,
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
