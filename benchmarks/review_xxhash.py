"""Compare review reachability and historical tests on the archived XXH32 implementation."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import tempfile
from time import monotonic

from api_migration import ROOT
from branch_merge_trials import EXISTING, grade
from concurrent_git import commit, git
from history_patch_controls import history
from integrated_maintenance import build_library
from migration_replay import restore
from native_example_batch_trials import workload
from review_calibration import graph_query
from xxhash_contracts import example_edits, fixture_bytes, reference_data
from xxhash_examples import check, oracle_examples
from xxhash_history import inject_graph_fault
from xxhash_history_controls import CRATE, inject_control_fault

MEASUREMENTS = ROOT / "docs/measurements"
MANIFEST = "review-examples.json"


def existing_unit(arm, project):
    if arm == "rust":
        return project / CRATE / "src/xxh32_common.rs", ".rotate_left(13)"
    return project / "xxhash.h", "XXH_rotl32(acc, 13)"


def graph_checks(binary, graph):
    report, _ = graph_query(binary, graph, "verify", {})
    checks = report["function_checks"]
    if not checks or any(row["actual"] is None for row in checks):
        raise ValueError("native examples did not all finish with a result")
    return checks


def abi_grade(arm, project, directory, binary):
    checks = grade(arm, project, directory, binary, {})
    return {"passed": checks["passes"], "failed": checks["failures"]}


def review_pages(binary, graph, section):
    request = {"base_commit": "HEAD", "section": section}
    seen = set()
    while True:
        report, length = graph_query(binary, graph, "review", request)
        ids = [item["id"] for item in report["items"]]
        if ids != sorted(set(ids)) or seen.intersection(ids):
            raise ValueError("review returned duplicate or unordered results")
        seen.update(ids)
        yield report, length
        after = report["next_after"]
        if after is None:
            break
        if not ids or after != ids[-1]:
            raise ValueError("invalid continuation")
        request = dict(request, base_commit=report["base_commit"], after=after, revision=report["revision"])


def rename_c_symbol(binary, graph, root, baseline_count):
    original = graph.read_bytes()
    snapshot = json.loads(original)
    (id_text, export), = [(identifier, node) for identifier, node in snapshot["nodes"].items()
                          if node.get("symbol") == "XXH32_unseeded"]
    symbol = "XXH32_unseeded_renamed"
    try:
        result, _ = graph_query(binary, graph, "apply", {"revision": snapshot["revision"], "verify": True,
            "edits": [{"op": "replace", "id": int(id_text), "node": {**export, "symbol": symbol}}]})
        if len(result["verified_requirements"]) != baseline_count:
            raise ValueError("the C symbol edit should preserve all internal function examples")
        report, _ = graph_query(binary, graph, "review", {"base_commit": "HEAD", "section": "boundaries"})
        row, = report["items"]
        if (row["id"] != int(id_text) or row.get("changed_fields") != ["symbol"]
                or report["checked"]["external_clients"] != "not_checked"):
            raise ValueError("review did not isolate the public C symbol edit")
        outside = abi_grade("coctra", graph.parent, root / "coctra-renamed", binary)
        if outside["failed"] != {"XXH32_unseeded": 120}:
            raise ValueError("independent clients should detect the removed name only")
        return {"internal_examples_passed": baseline_count, "boundary_fields": row["changed_fields"],
                "checked_external_clients": report["checked"]["external_clients"], "external_failures": outside["failed"]}
    finally:
        graph.write_bytes(original)


def inspect_graph(binary, root, oracle):
    project = root / "coctra"
    graph, expected = workload(project, binary, len(oracle))
    initial = graph_checks(binary, graph)
    if [row["actual"] for row in initial[-len(expected):]] != expected or not all(row["passed"] for row in initial):
        raise ValueError("invalid prepared XXH32 examples")
    git(project, "init", "--quiet")
    (project / ".git/info/exclude").write_text(".coctra.lock\n")
    commit(project, "Preserve approved XXH32 and its examples")
    previous = abi_grade("coctra", project, root / "coctra-before", binary)
    renamed_c = rename_c_symbol(binary, graph, root, len(initial))
    _, location, _ = example_edits(graph, oracle)
    inject_graph_fault(binary, graph, location)

    scope, _ = graph_query(binary, graph, "review", {"base_commit": "HEAD", "section": "boundaries"})
    if scope["changes"]["updated"] != 1 or scope["next_after"] is not None:
        raise ValueError("expected one private edit with a finite public impact list")
    corrupted = graph_checks(binary, graph)
    failed = {row["requirement"]: row for row in corrupted if not row["passed"]}
    if not failed or scope["impact"]["requirements"] != len(initial):
        raise ValueError("scope omitted affected retained examples")
    abi = abi_grade("coctra", project, root / "coctra-candidate", binary)
    if not abi["failed"] or previous["failed"]:
        raise ValueError("independent C ABI grading did not distinguish the block round fault")

    # Construct a staged snapshot where every currently failing expectation
    # has been changed to the candidate's actual result. Keep fixtures and IDs.
    payload = json.loads(graph.read_bytes())
    for identifier, check_row in failed.items():
        node = payload["nodes"][str(identifier)]
        if not node["retained"] or node["expected_result"] != check_row["expected"]:
            raise ValueError("test specimen did not change only retained expectations")
        node["expected_result"] = check_row["actual"]
    payload["revision"] += 1
    graph.write_text(json.dumps(payload, separators=(",", ":")) + "\n")
    if not all(row["passed"] for row in graph_checks(binary, graph)):
        raise ValueError("the intentionally rewritten expectations should pass")
    recorded = graph.read_bytes()
    checked = set()
    count = response_bytes = 0
    started = monotonic()
    for report, length in review_pages(binary, graph, "prior_examples"):
        count += 1
        response_bytes += length
        for row in report["items"]:
            old = failed[row["id"]]
            result = row["observation"]
            if (row["status"], result["expected"], result["actual"]) != ("failed", old["expected"], old["actual"]):
                raise ValueError("historical replay did not reproduce the original failure")
            checked.add(row["id"])
    if checked != set(failed) or graph.read_bytes() != recorded:
        raise ValueError("historical replay missed an example or changed its candidate")
    detailed_seconds = monotonic() - started
    started = monotonic()
    summary, summary_bytes = graph_query(binary, graph, "review", {
        "base_commit": scope["base_commit"], "revision": payload["revision"], "section": "prior_summary",
    })
    summary_seconds = monotonic() - started
    totals = {"total": len(failed), "failed": len(failed), "passed": 0, "inconclusive": 0, "not_run": 0}
    if (summary["prior_summary"] != totals or summary["next_after"] is not None
            or [row["id"] for row in summary["items"]] != sorted(failed)[:4]
            or graph.read_bytes() != recorded):
        raise ValueError("one review summary did not account for the same historical failures")
    started = monotonic()
    paired, paired_bytes = graph_query(binary, graph, "review", {
        "base_commit": scope["base_commit"], "revision": payload["revision"],
        "section": "prior_summary", "compare_baseline": True,
    })
    paired_seconds = monotonic() - started
    comparison = dict.fromkeys(("candidate_unchecked", "baseline_unchecked", "fails_in_both",
                                "resolved", "passes_in_both"), 0)
    comparison["regression"] = len(failed)
    if (paired["baseline_comparison"] != comparison or paired["prior_summary"] != totals
            or any(row["baseline"]["observation"]["actual"] != failed[row["id"]]["expected"]
                   for row in paired["items"]) or graph.read_bytes() != recorded):
        raise ValueError("paired review did not reproduce the passing baseline")
    return {"arm": "coctra", "baseline_saved": len(initial), "base_abi": previous, "candidate_abi": abi,
            "renamed_c_symbol": renamed_c,
            "projected_impact": scope["impact"], "changed_boundary_ids": [row["id"] for row in scope["items"]],
            "historical_failures": len(failed), "historical_XXH32_failures": sum(
                row["requirement"] in failed for row in corrupted[-len(expected):]),
            "review_pages": count, "review_bytes": response_bytes,
            "historical_seconds": round(detailed_seconds, 6),
            "summary": {"checks": totals, "examples_shown": len(summary["items"]),
                        "bytes": summary_bytes, "seconds": round(summary_seconds, 6)},
            "paired_summary": {"comparison": comparison, "bytes": paired_bytes,
                               "seconds": round(paired_seconds, 6)}}


def inspect_text(arm, binary, root, oracle):
    origin = root / f"{arm}-archives"
    _, _, archive = history(arm, origin)
    project = root / arm
    restore(MEASUREMENTS / f"integrated-maintenance-{arm}.sources", archive, project)
    seeds = oracle_examples(oracle, fixture_bytes, EXISTING)
    tests = [row for row in seeds if row["symbol"] == "XXH32"]
    for row in tests:
        row["bytes"] = list(row["bytes"])
    (project / MANIFEST).write_text(json.dumps(tests, separators=(",", ":")) + "\n")
    git(project, "init", "--quiet")
    commit(project, "Preserve approved XXH32 and its examples")
    native = build_library(arm, project, root / f"{arm}-before", binary)
    if not all(row["passed"] for row in check(native, seeds)):
        raise ValueError("archived independent public consumer failed against the baseline")

    source, rotation = existing_unit(arm, project)
    inject_control_fault(source, rotation)
    library = build_library(arm, project, root / f"{arm}-candidate", binary)
    verdict = check(library, seeds)
    fails = [row for row in verdict if not row["passed"]]
    if not fails:
        raise ValueError("runtime checker did not identify the private rotation fault")
    expected = check(library, tests)
    for test, row in zip(tests, expected, strict=True):
        test["expected"] = row["actual"]
    (project / MANIFEST).write_text(json.dumps(tests, separators=(",", ":")) + "\n")
    if not all(row["passed"] for row in check(library, tests)):
        raise ValueError("rewritten current tests should pass")
    started = monotonic()
    baseline = json.loads(git(project, "show", f"HEAD:{MANIFEST}").stdout)
    changed = [previous for previous, current in zip(baseline, tests, strict=True)
               if previous["expected"] != current["expected"]]
    replayed = check(library, changed)
    if not replayed or any(row["passed"] for row in replayed):
        raise ValueError("replaying the Git fixtures did not expose the original behavior")
    replay_seconds = monotonic() - started
    started = monotonic()
    previous = check(native, changed)
    current = check(library, changed)
    paired_regressions = sum(old["passed"] and not new["passed"] for old, new in zip(previous, current, strict=True))
    if paired_regressions != len(replayed):
        raise ValueError("paired control did not reproduce the passing baseline")
    return {"arm": arm, "baseline_saved": len(baseline), "candidate_abi": {
                "passed": Counter(row["symbol"] for row in verdict if row["passed"]),
                "failed": Counter(row["symbol"] for row in fails)},
            "historical_XXH32_failures": len(replayed),
            "historical_seconds_using_built_library": round(replay_seconds, 6),
            "paired_XXH32_regressions": paired_regressions,
            "paired_seconds_using_built_libraries": round(monotonic() - started, 6),
            "git_changed_files": git(project, "diff", "--name-only").stdout.splitlines()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/coctra")
    args = parser.parse_args()
    binary = args.binary.resolve()
    oracle, _ = reference_data()
    print(json.dumps({"binary_sha256": sha256(binary.read_bytes()).hexdigest(),
                      "independent_XXH32_examples": len(oracle)}), flush=True)
    with tempfile.TemporaryDirectory(prefix="review-xxhash-") as directory:
        root = Path(directory)
        graph = inspect_graph(binary, root, oracle)
        print(json.dumps(graph, sort_keys=True), flush=True)
        for arm in ("rust", "cpp"):
            control = inspect_text(arm, binary, root, oracle)
            if any(control[key] != graph[key] for key in ("candidate_abi", "historical_XXH32_failures")):
                raise ValueError("the native controls disagree about the known rotation regression")
            print(json.dumps(control, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
