#!/usr/bin/env python3
"""Compare two Mizume versions on local repairs to the same TSV program."""

import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile

from benchmarks.agents.compare import ARTIFACTS, launch
from benchmarks.support import ROOT, submit
from benchmarks.files import tsv


FAULTS = {
    "digit_limit": (
        102, 3, 2, "hundreds",
        "A file containing D, a tab, 100 and LF now exits with 65. Valid amounts are 0 through 999, "
        "with up to three digits and no leading zero on multi-digit amounts. The maximum_amount policy "
        "is correct. Locate the defective scanner condition.",
    ),
    "separator": (
        62, 9, 32, "mixed_keys",
        "Valid rows with a tab separator now exit with 65, and a row with a space instead of a tab "
        "can be accepted. The separator must be a single ASCII tab (9). Locate the defective scanner condition.",
    ),
}


def seed(binary, source, fault):
    operations = [json.loads(line) for line in (ROOT / "examples/tsv.jsonl").read_text().splitlines()]
    submit(binary, source, [op for op in operations if op["op"] not in {"verify", "compile"}])
    snapshot, = submit(binary, source, [{"op": "inspect"}])
    node_id, good, bad, _, _ = fault
    node = snapshot["nodes"].get(str(node_id))
    if node != {"kind": "i32", "value": good}:
        raise ValueError(f"TSV fixture changed at node {node_id}")
    submit(binary, source, [
        {"op": "begin", "revision": snapshot["revision"]},
        {"op": "replace", "id": node_id, "node": {**node, "value": bad}},
        {"op": "commit"},
    ])
    return snapshot


def trial(args, fault, workspace, evaluation):
    source = workspace / ARTIFACTS["mizume"]
    original = seed(args.binary, source, fault)
    before, = submit(args.binary, source, [{"op": "inspect"}])
    seed_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    broken = evaluation / "broken"
    submit(args.binary, source, [{"op": "compile", "output": str(broken)}])
    probe = next(case for case in tsv.cases() if case.name == fault[3])
    with tempfile.TemporaryDirectory(prefix="fault-", dir=evaluation) as folder:
        previous = tsv.OUTPUT_BEFORE if probe.destination == "existing" else None
        result, _ = tsv.exercise(broken, Path(folder), probe, (tsv.EXIT_DATA, previous))
    if not result["passed"]:
        raise ValueError(f"TSV fixture did not reproduce {probe.name}")

    prompt = (
        "Repair the existing TSV aggregator. " + fault[4]
        + " Preserve all other behavior and the persisted requirements. Inspect only the relevant "
          "part of the graph and make the smallest structural edit. Use verify to check the result."
    )
    row = {"fault_probe": result, "input_sha256": seed_hash}
    row.update(launch(args, "mizume", workspace, prompt, file_cli=True))
    try:
        after, = submit(args.binary, source, [{"op": "inspect"}])
        row["changed_nodes"] = sorted(
            int(key) for key in before["nodes"].keys() | after["nodes"].keys()
            if before["nodes"].get(key) != after["nodes"].get(key)
        )
        row["restored_graph"] = all(after[field] == original[field] for field in ("entry", "nodes", "next_id"))
        repaired = evaluation / "repaired"
        submit(args.binary, source, [{"op": "compile", "output": str(repaired)}])
        row["grade"] = tsv.grade(repaired, evaluation, task="tsv-sum", stage="repair")
        verification, = submit(args.binary, source, [{"op": "verify"}])
        row["stored_checks"] = [check["passed"] for check in verification["checks"]]
        row["success"] = (
            row["failure"] is None and row["within_token_budget"] is True and row["observed_only_mizume_tools"]
            and row["restored_graph"] and row["changed_nodes"] == [fault[0]] and after["revision"] > before["revision"]
            and len(row["stored_checks"]) == 5 and all(row["stored_checks"]) and row["grade"]["passed"]
            and any(step.get("committed_revision") == after["revision"] and step["status"] == "completed"
                    for step in row["mizume_trace"])
        )
    except ValueError as error:
        row.update(success=False, evaluation_error=str(error))
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=lambda path: Path(path).resolve(), required=True)
    parser.add_argument("--candidate", type=lambda path: Path(path).resolve(), required=True)
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--model", required=True)
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--seconds", type=int, default=150)
    parser.add_argument("--token-budget", type=int, default=350_000)
    args = parser.parse_args()
    if min(args.trials, args.seconds, args.token_budget) < 1:
        parser.error("trials, seconds and token budget must be positive")
    versions = {arm: getattr(args, arm) for arm in ("baseline", "candidate")}
    print(json.dumps({
        "model": args.model, "trials": args.trials, "seconds": args.seconds, "token_budget": args.token_budget,
        "versions": {arm: hashlib.sha256(binary.read_bytes()).hexdigest() for arm, binary in versions.items()},
    }), flush=True)
    for pair in range(args.trials):
        for index, (name, fault) in enumerate(FAULTS.items()):
            arms = list(versions)
            if (pair + index) % 2:
                arms.reverse()
            for arm in arms:
                print(f"{name} pair {pair + 1} {arm}", file=sys.stderr, flush=True)
                args.binary = versions[arm]
                with tempfile.TemporaryDirectory(prefix="mizume-tsv-recovery-") as folder:
                    workspace, evaluation = Path(folder) / "workspace", Path(folder) / "evaluation"
                    workspace.mkdir()
                    evaluation.mkdir()
                    row = trial(args, fault, workspace, evaluation)
                print(json.dumps({"fault": name, "pair": pair + 1, "arm": arm, **row}), flush=True)


if __name__ == "__main__":
    main()
