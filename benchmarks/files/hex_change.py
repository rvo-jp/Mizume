"""Compare MCP versions on the same accepted lowercase decoder handoff."""

import argparse
import hashlib
import json
from pathlib import Path
import statistics
import sys
import tempfile

from benchmarks.files import file_cli
from benchmarks.files import hex_decode
from benchmarks.agents.compare import ARTIFACTS, provenance
from benchmarks.support import ROOT, submit
from benchmarks.files.tsv_compare import artifact_sha256, build, policy_bytes, trial


def prepare(binary, folder, snapshot=None):
    source = folder / ARTIFACTS["mizume"]
    if snapshot is not None:
        source.write_bytes(snapshot.read_bytes())
    else:
        commands = []
        for line in (ROOT / "examples/hex.jsonl").read_text().splitlines():
            op = json.loads(line)
            if op["op"] == "verify":
                break
            commands.append(op)
        submit(binary, source, commands)
    graph, checks = submit(binary, source, [{"op": "inspect"}, {"op": "verify"}])
    if file_cli.requirement_failures(graph, checks, hex_decode.required_checks("initial")):
        raise ValueError("invalid persisted requirements in initial decoder")
    initial = build("mizume", source, binary, folder)
    grade = hex_decode.grade(initial, folder, stage="initial")
    if not grade["passed"]:
        raise ValueError("initial decoder failed native grading")
    return artifact_sha256([source]), ({source.name: source.read_bytes()}, policy_bytes("mizume", source), grade)


def assess(rows):
    summaries = {}
    for arm in ("baseline", "candidate"):
        trials = [row for row in rows if row["arm"] == arm]
        passed = [row for row in trials if row["success"]]
        summary = {"attempted": len(trials), "passed": len(passed)}
        if passed:
            for metric in ("input_tokens", "output_tokens", "tool_calls", "seconds"):
                summary[metric] = statistics.median(row[metric] for row in passed)
        summaries[arm] = summary
    pairs = {row["pair"] for row in rows}
    expected = {(arm, pair) for arm in summaries for pair in pairs}
    result = {"summary": summaries, "status": "insufficient_pairs"}
    if len(pairs) < 3 or len(expected) != len(rows) or expected != {(r["arm"], r["pair"]) for r in rows}:
        return result
    if not all(row["success"] for row in rows):
        return {**result, "status": "evaluated", "meets_change_thresholds": False}
    sessions = {row.get("session_sha256") for row in rows}
    if None in sessions or len(sessions) != len(rows):
        return {**result, "status": "unverified_independent_sessions"}
    old, new = summaries["baseline"], summaries["candidate"]
    result.update(status="evaluated", meets_change_thresholds=(
        new["input_tokens"] <= 0.8 * old["input_tokens"] and new["seconds"] <= 1.2 * old["seconds"]
    ))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arm in ("baseline", "candidate"):
        parser.add_argument("--" + arm, type=lambda path: Path(path).resolve(), required=True)
    seed_options = parser.add_mutually_exclusive_group()
    seed_options.add_argument("--initial-spg", type=Path, help="use an existing accepted decoder handoff")
    seed_options.add_argument("--capture-initial", type=Path,
                              help="build with the baseline once and save the accepted initial SPG to a new path")
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--model", required=True)
    parser.add_argument("--pairs", type=int, default=3)
    parser.add_argument("--seconds", type=int, default=180)
    parser.add_argument("--token-budget", type=int, default=350_000)
    args = parser.parse_args()
    if min(args.pairs, args.seconds, args.token_budget) < 1:
        parser.error("pairs and budgets must be positive")
    if args.capture_initial is not None and (args.capture_initial.exists() or not args.capture_initial.parent.is_dir()):
        parser.error("--capture-initial needs an unused filename in an existing directory")
    args.task, args.agent = hex_decode.TASK, "codex"
    versions = {arm: getattr(args, arm) for arm in ("baseline", "candidate")}
    with tempfile.TemporaryDirectory(prefix="mizume-hex-change-") as scratch:
        folder = Path(scratch)
        snapshot = args.initial_spg
        if args.capture_initial is not None:
            args.binary = args.baseline
            initial = trial(args, "mizume", folder / "capture", capture_initial=args.capture_initial)["initial"]
            print(json.dumps({"seed_trial": initial}), flush=True)
            if not initial["success"]:
                parser.exit(1, "baseline agent did not produce an accepted initial decoder\n")
            snapshot = args.capture_initial
        args.binary = args.candidate
        seed_hash, seed = prepare(args.baseline, folder, snapshot)
        print(json.dumps({
            "model": args.model, "environment": provenance(args), "pairs": args.pairs,
            "seconds": args.seconds, "token_budget": args.token_budget, "input_sha256": seed_hash,
            "versions": {arm: hashlib.sha256(binary.read_bytes()).hexdigest() for arm, binary in versions.items()},
        }), flush=True)
        rows = []
        for pair in range(args.pairs):
            for arm in (list(versions) if pair % 2 == 0 else list(reversed(versions))):
                print(f"pair {pair + 1} {arm}", file=sys.stderr, flush=True)
                args.binary = versions[arm]
                row = trial(args, "mizume", folder / f"{pair}-{arm}", change_seed=seed)["change"]
                if row["input_sha256"] != seed_hash:
                    raise ValueError("trial did not receive the accepted handoff")
                row.update(pair=pair + 1, arm=arm)
                rows.append(row)
                print(json.dumps(row), flush=True)
        print(json.dumps({"assessment": assess(rows)}), flush=True)


if __name__ == "__main__":
    main()
