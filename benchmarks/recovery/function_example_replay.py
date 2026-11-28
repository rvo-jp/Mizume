"""Run stored scalar examples on each accepted Mizume migration, faulty handoff and repair."""

import argparse
import hashlib
import json
from pathlib import Path
import tempfile

from benchmarks.migration.api_migration import ARTIFACTS
from benchmarks.support import GraphEdits, ROOT, inspect_solution, submit
from benchmarks.migration.migration_replay import restore
from benchmarks.migration.migration_report import summarize
from benchmarks.migration.public_migration import function, wrap


def examples(callers, unrelated):
    high, low = 2**31 - 1, -(2**31)
    cases = [("rates", "fee", [0], 3), ("rates", "fee", [high], wrap(high + 3)),
            ("rates", "fee_with_delta", [low, -1], high),
            ("routes", "route_0000", [high], wrap(high + 3)),
            ("routes", f"route_{callers - 1:04d}", [high], wrap(high + callers - 1 + 3))]
    if unrelated:
        cases.append(("routes", f"reserve_{unrelated - 1:04d}", [low], wrap(low - unrelated + 1)))
    return cases


def install_graph_examples(source, binary, cases):
    graph, names = inspect_solution(binary, source)
    edits = GraphEdits(graph["revision"], graph["next_id"])
    identities = []
    for module, name, inputs, wanted in cases:
        target = function(names, module, name)
        requirement = edits.node("requirement", statement=f"Check {module}::{name}", targets=[target],
                                 inputs=inputs, expected_result=wanted)
        identities.append((requirement, target))
    edits.commit(binary, source)
    return identities


def replay(row, stage, key, config, directory, binary):
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        restore(directory, key, root)
        source = root / ARTIFACTS["mizume"]
        original_size = source.stat().st_size
        selected = examples(config["callers"], config["unrelated"])
        identities = install_graph_examples(source, binary, selected)
        cases = [(requirement, target, wanted, wrap(inputs[0] - 3) if stage == "fault" and name == "fee" else wanted)
                 for (requirement, target), (_, name, inputs, wanted) in zip(identities, selected, strict=True)]
        snapshot = source.read_bytes()
        result, = submit(binary, source, [{"op": "verify"}])
        for item, (requirement, target, wanted, observed) in zip(result["function_checks"], cases, strict=True):
            if item != {"requirement": requirement, "function": target, "expected": wanted, "actual": observed,
                        "execution": {"status": "exited", "code": 0}, "passed": observed == wanted}:
                raise ValueError(f"unexpected function observation for {stage} requirement {requirement}")
        if snapshot != source.read_bytes():
            raise ValueError("read-only verification changed the snapshot")
        return {"repetition": row["repetition"], "stage": stage, "source_sha256": key,
                "added_bytes": len(snapshot) - original_size, "snapshot_unchanged": True,
                "function_checks": result["function_checks"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("sources", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    data = args.report.read_bytes()
    header, *rows = map(json.loads, data.splitlines())
    config = header["config"]
    summary = summarize(config, rows)
    if (config.get("scenario") != "public" or config["callers"] != 200 or config["unrelated"] != 200
            or summary["summary"]["mizume"]["completed"] != 5):
        raise ValueError("expected the registered full-scale comparison with five complete Mizume handoffs")
    binary = args.binary.resolve()
    print(json.dumps({"binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
                      "report_sha256": hashlib.sha256(data).hexdigest()}))
    for row in rows:
        if row["arm"] != "mizume":
            continue
        if row["phase"] == "recovery":
            print(json.dumps(replay(row, "fault", row["input_sha256"], config, args.sources, binary)), flush=True)
        print(json.dumps(replay(row, row["phase"], row["output_sha256"], config, args.sources, binary)), flush=True)


if __name__ == "__main__":
    main()
