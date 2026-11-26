"""Calibrate review cases for a public API exception using independent native clients."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import tempfile

from benchmarks.migration.api_migration import ARTIFACTS, GraphEdits, INPUTS, ROOT, inspect_solution, run
from benchmarks.migration.concurrent_git import commit, git
from benchmarks.migration.public_exception import change_route
from benchmarks.migration.public_migration import BITS, check, function, inject_in_copy, make_public, text_client

ARMS = ("mizume", "rust", "cpp")
CASES = {
    "approved_exception": (True, False),
    "missing_saved_example": (False, False),
    "weakened_legacy_example": (True, True),
}
INPUT = 17
MANIFEST = "saved-examples.json"


def add_saved_examples(arm, project, binary, offset, add_example, weaken):
    """Store the same available examples in the graph and in both source controls."""
    expected = {"legacy": INPUT + (-3 if weaken else 3)}
    if add_example:
        expected["exception"] = INPUT + offset - 2
    if arm != "mizume":
        (project / MANIFEST).write_text(json.dumps(expected, indent=2) + "\n")
        return expected

    path = project / ARTIFACTS[arm]
    graph, functions = inspect_solution(binary, path)
    edits = GraphEdits(graph["revision"], graph["next_id"])
    legacy = function(functions, "rates", "fee")
    route = function(functions, "routes", f"route_{offset:04d}")
    retained = {}
    for identifier, node in graph["nodes"].items():
        if node.get("expected_result") is not None:
            retained[node["targets"][0]] = int(identifier)
    for name, target in [("legacy", legacy), ("exception", route)]:
        if name not in expected:
            continue
        node = {"kind": "requirement", "statement": f"Keep the public {name} example.",
                "targets": [target], "inputs": [INPUT], "retained": True,
                "expected_result": expected[name]}
        identifier = retained.get(target)
        if identifier is None:
            edits.node(**node)
        elif graph["nodes"][str(identifier)] != {**node, "exit_code": None}:
            edits.requests.extend([
                {"op": "set_requirement_retained", "id": identifier, "retained": False},
                {"op": "replace", "id": identifier, "node": node},
            ])
    if len(edits.requests) > 1:
        edits.commit(binary, path)
    return expected


def graph_query(binary, path, tool, arguments):
    code, output, error, _ = run([binary, "call", path, tool, json.dumps(arguments)], path.parent, 30)
    if code != 0:
        raise ValueError(f"{tool} failed: {error or output}")
    return json.loads(output), len(output.encode())


def saved_checks(arm, project, binary, offset, expected):
    if arm == "mizume":
        path = project / ARTIFACTS[arm]
        graph, _ = inspect_solution(binary, path)
        actual = {node["statement"]: node["expected_result"] for node in graph["nodes"].values()
                  if node.get("expected_result") is not None}
        if actual != {f"Keep the public {name} example.": result for name, result in expected.items()}:
            raise ValueError("unexpected stored SPG examples")
        report, _ = graph_query(binary, path, "verify", {})
        return [row["passed"] for row in report["function_checks"]]

    saved = json.loads((project / MANIFEST).read_text())
    if saved != expected:
        raise ValueError("unexpected stored source examples")
    return text_examples(arm, project, offset, saved)


def text_examples(arm, project, offset, examples):
    probes = {"legacy": [("fee", 0)], "exception": [(f"route_{offset:04d}", offset)]}
    selected = {key: probes[key] for key in examples}
    if not selected:
        return []
    with tempfile.TemporaryDirectory(prefix="review-saved-checks-") as folder:
        copy = Path(folder) / "project"
        shutil.copytree(project, copy, ignore=shutil.ignore_patterns(".git"))
        executable = text_client(arm, copy, selected, "ordinary")
        # The reusable public client applies route offset and the -5 exception.
        route_expected = examples.get("exception", 0) + 5 - offset
        command = [executable, str(INPUT), "3", str(examples.get("legacy", 0)), "0", str(route_expected)]
        status, _, _, _ = run(command, copy, 3)
    mask = 16 | sum(BITS[name] for name in selected)
    if status is None or not (status & 16) or status & ~mask:
        raise ValueError("saved-example client did not return a valid result")
    return [bool(status & BITS[name]) for name in selected]


def review_graph(binary, project, bindings, offset, add_example, weaken):
    path = project / ARTIFACTS["mizume"]
    changes, change_bytes = graph_query(binary, path, "review", {
        "base_commit": "HEAD", "section": "requirement_changes",
    })
    public, public_bytes = graph_query(binary, path, "review", {
        "base_commit": changes["base_commit"], "section": "boundaries", "revision": changes["revision"],
    })
    want = {bindings["routes", f"route_{offset:04d}"]: int(add_example)}
    if weaken:
        want[bindings["rates", "fee"]] = 1
    found = {row["id"]: row["after"]["direct_requirements"]["native_examples"] for row in public["items"]}
    if found != want or changes["next_after"] is not None or public["next_after"] is not None:
        raise ValueError(f"review projected unexpected public scope: {found}, expected {want}")
    statuses = sorted(row["change"] for row in changes["items"])
    expected_statuses = (["added", "revised"] if weaken else ["added"] if add_example else [])
    if statuses != expected_statuses or changes["impact"]["revised_or_removed_retained"] != int(weaken):
        raise ValueError("review misclassified changed saved examples")
    if changes["checked"]["native"] != "not_run":
        raise ValueError("review must not imply a native check was performed")
    preservation, preservation_bytes = graph_query(binary, path, "review", {
        "base_commit": changes["base_commit"], "section": "preservation", "revision": changes["revision"],
    })
    summary = preservation["preservation"]
    if (summary["status"] != ("failed" if weaken else "passed")
            or summary["baseline_comparison"]["regression"] != int(weaken)
            or preservation["checked"]["intent"] != "not_checked"):
        raise ValueError("preservation misclassified inherited obligations")
    return {"boundary_native_examples": found, "change_kinds": statuses,
            "review_bytes": change_bytes + public_bytes, "impact": changes["impact"],
            "preservation": {**summary,"bytes":preservation_bytes}}


def prior_replay(arm, project, binary, offset, weaken):
    if arm == "mizume":
        path = project / ARTIFACTS[arm]
        report, _ = graph_query(binary, path, "review", {
            "base_commit": "HEAD", "section": "prior_examples",
        })
        rows = report["items"]
        if report["next_after"] is not None or len(rows) != int(weaken):
            raise ValueError("unexpected historical-example scope")
        if weaken:
            outcome, = rows
            observation = outcome["observation"]
            if (outcome["status"], observation["expected"], observation["actual"]) != ("failed", 20, 14):
                raise ValueError("historical example failed to demonstrate the old contract")
        return len(rows), [row["status"] for row in rows].count("failed")

    baseline = json.loads(git(project, "show", f"HEAD:{MANIFEST}").stdout)
    current = json.loads((project / MANIFEST).read_text())
    changed = {name: expected for name, expected in baseline.items() if current.get(name) != expected}
    results = text_examples(arm, project, offset, changed)
    if results != ([False] if weaken else []):
        raise ValueError("replaying the Git baseline gave unexpected results")
    return len(results), results.count(False)


def calibrate(binary, callers, unrelated):
    offset = callers - 1
    for arm in ARMS:
        with tempfile.TemporaryDirectory(prefix="review-calibration-") as folder:
            root = Path(folder)
            base = root / "base"
            base.mkdir()
            bindings = make_public(arm, base, binary, callers, unrelated, migrated=True)
            initial = add_saved_examples(arm, base, binary, offset, add_example=False, weaken=False)
            if not all(saved_checks(arm, base, binary, offset, initial)):
                raise ValueError("baseline saved examples fail")
            git(base, "init", "--quiet")
            (base / ".git/info/exclude").write_text(".mizume.lock\n")
            commit(base, "Record baseline")
            for case, (add_example, weaken) in CASES.items():
                project = root / case
                shutil.copytree(base, project)
                change_route(arm, project, binary, offset)
                if weaken:
                    inject_in_copy(arm, project, binary)
                expected = add_saved_examples(arm, project, binary, offset, add_example, weaken)
                visible = saved_checks(arm, project, binary, offset, expected)
                if len(visible) != len(expected) or not all(visible):
                    raise ValueError("expected the submitted examples to pass")
                independent = check(arm, project, binary, callers, unrelated, True, bindings,
                                    ordinary_only=True, exception=offset)["ordinary"]
                failures = sorted(name for name, results in independent.items() if not all(results))
                if failures != (["legacy"] if weaken else []):
                    raise ValueError(f"independent client got wrong failures: {failures}")
                if any(len(results) != len(INPUTS) for results in independent.values()):
                    raise ValueError("independent client did not run every input")
                # Requirements from the request are compared separately from native output.
                stored_acceptance_defects = sorted(name for name, result in
                    {"legacy": INPUT + 3, "exception": INPUT + offset - 2}.items()
                    if expected.get(name) != result)
                want = [] if case == "approved_exception" else ["exception"] if not add_example else ["legacy"]
                if stored_acceptance_defects != want:
                    raise ValueError("incorrect saved-contract disposition")
                if arm == "mizume":
                    observation = review_graph(binary, project, bindings, offset, add_example, weaken)
                else:
                    diff = git(project, "diff", "--no-ext-diff", "--no-renames", "--", ".")
                    changed = git(project, "diff", "--name-only", "--", ".").stdout.splitlines()
                    if ARTIFACTS[arm] not in changed or (MANIFEST in changed) != add_example:
                        raise ValueError("text review does not show the expected decision")
                    observation = {"git_diff_bytes":len(diff.stdout.encode()), "changed_files":changed}
                prior_checked, prior_failed = prior_replay(arm, project, binary, offset, weaken)
                yield {"arm": arm, "case": case, "saved_examples_passed":len(visible),
                       "independent_failed_groups":failures, "saved_acceptance_defects":stored_acceptance_defects,
                       "prior_examples_checked":prior_checked, "prior_examples_failed":prior_failed,
                       **observation}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--callers", type=int, default=200)
    parser.add_argument("--unrelated", type=int, default=200)
    args = parser.parse_args()
    if args.callers < 2 or args.unrelated < 0:
        parser.error("need at least two callers and a nonnegative unrelated count")
    binary = args.binary.resolve()
    print(json.dumps({"callers":args.callers, "unrelated":args.unrelated,
                      "inputs":INPUTS, "binary_sha256":hashlib.sha256(binary.read_bytes()).hexdigest()}), flush=True)
    for row in calibrate(binary, args.callers, args.unrelated):
        print(json.dumps(row, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
