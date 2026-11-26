"""Replay the legacy default regression with and without a retained forwarding requirement."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import tempfile

from benchmarks.migration.api_migration import ARTIFACTS, GraphEdits, INPUTS, ROOT, inspect_solution, run, submit
from benchmarks.agents.compare import BuildError
from benchmarks.migration.migration_replay import restore
from benchmarks.migration.migration_report import summarize
from benchmarks.migration.public_migration import (BITS, expected_bases, function, graph_client, groups, inject_in_copy,
                              make_public, verify_fault, wrap)


def exercise(project, binary, config, bindings):
    graph = project / ARTIFACTS["mizume"]
    state, names = inspect_solution(binary, graph)
    legacy = function(names, "rates", "fee")
    variant = function(names, "rates", "fee_with_delta")
    controls = project.parent / "control"
    shutil.copytree(project, controls)
    inject_in_copy("mizume", controls, binary)
    fault = verify_fault("mizume", controls, binary, config["callers"], config["unrelated"], bindings)
    size = graph.stat().st_size
    edits = GraphEdits(state["revision"], state["next_id"])
    contract = {"kind": "requirement", "retained": True, "statement": "Preserve the old public forwarding default.",
                "targets": [legacy], "delegation": {"function": variant, "default": 3}}
    requirement = edits.node(**contract)
    edits.commit(binary, graph)
    snapshot = graph.read_bytes()
    try:
        inject_in_copy("mizume", project, binary)
    except BuildError as error:
        if error.codes != ["delegation_mismatch"]:
            raise
    else:
        raise ValueError("persisted requirement accepted the legacy regression")
    if graph.read_bytes() != snapshot:
        raise ValueError("rejected change altered the committed graph")

    # Revise a business decision explicitly, leaving the migrated routes at the original default.
    state, _ = inspect_solution(binary, graph)
    nodes = state["nodes"]
    old_call = nodes[str(nodes[str(legacy)]["result"])]
    literal = old_call["args"][-1]
    contract["delegation"]["default"] = 4
    submit(binary, graph, [{"op": "begin", "revision": state["revision"]},
                           {"op": "set_requirement_retained", "id": requirement, "retained": False},
                           {"op": "replace", "id": requirement, "node": contract},
                           {"op": "replace", "id": literal, "node": {"kind": "i32", "value": 4}},
                           {"op": "commit"}])
    selected = groups(config["callers"], config["unrelated"], True)
    exe = graph_client(project, binary, selected, "ordinary", bindings)
    mask = 16 + sum(BITS[group] for group in selected)
    for n, delta in INPUTS:
        old, new, route = expected_bases(n, delta, "ordinary")
        for expected, status in ((wrap(n + 4), mask), (old, mask - BITS["legacy"])):
            actual = run([exe, *map(str, (n, delta, expected, new, route))], project, 3)[0]
            if actual != status:
                raise ValueError(f"revised native client expected {status}, got {actual}")
    return {"control_fault": fault, "blocked_error": "delegation_mismatch", "preserved_snapshot": True,
            "extra_snapshot_bytes": len(snapshot) - size, "revised_client_cases": len(INPUTS) * 2}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("sources", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    binary = args.binary.resolve()
    with args.report.open() as stream:
        config = json.loads(next(stream))["config"]
        rows = [json.loads(line) for line in stream]
    summarize(config, rows)
    if config["scenario"] != "public":
        raise ValueError("expected public migration trials")
    print(json.dumps({"binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
                      "report_sha256": hashlib.sha256(args.report.read_bytes()).hexdigest()}))
    with tempfile.TemporaryDirectory() as temp:
        bindings = make_public("mizume", Path(temp), binary, config["callers"], config["unrelated"], False)
    for row in rows:
        if row["arm"] == "mizume" and row["phase"] == "migration":
            evidence = {"repetition": row["repetition"], "source": row["output_sha256"], "accepted": row["passed"]}
            if row["passed"]:
                with tempfile.TemporaryDirectory() as temp:
                    project = Path(temp) / "project"
                    project.mkdir()
                    restore(args.sources, row["output_sha256"], project)
                    evidence.update(exercise(project, binary, config, bindings))
            print(json.dumps(evidence), flush=True)


if __name__ == "__main__":
    main()
