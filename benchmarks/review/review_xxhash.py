"""Compare review reachability and historical tests on the archived XXH32 implementation."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import shutil
import tempfile
from time import monotonic

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.branch_merge_trials import EXISTING, grade
from benchmarks.migration.concurrent_git import commit, git
from benchmarks.recovery.draft_recovery import exchange
from benchmarks.recovery.history_patch_controls import history
from benchmarks.xxhash.integrated_maintenance import build_library
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.migration.migration_replay import restore
from benchmarks.native.native_example_batch_trials import semantic_snapshot, workload
from benchmarks.review.review_calibration import graph_query
from benchmarks.xxhash.xxhash_contracts import example_edits, fixture_bytes, reference_data, wrap
from benchmarks.xxhash.xxhash_examples import check, oracle_examples
from benchmarks.xxhash.xxhash_history import inject_graph_fault
from benchmarks.xxhash.xxhash_history_controls import CRATE, inject_control_fault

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


def review_pages(binary, graph, section, **options):
    request = {"base_commit": "HEAD", "section": section, **options}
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
        declared, size = graph_query(binary, graph, "review", {"base_commit":"HEAD", "section":"prior_c_abi"})
        if (declared["prior_c_abi"] != {"original":3,"preserved":2,"removed_symbols":1,
                "changed_signatures":0,"added_symbols":1} or declared["items"] != [
                    {"id":int(id_text), "status":"removed_symbol", "symbol":export["symbol"]},
                ] or declared["checked"]["external_clients"] != "not_checked"):
            raise ValueError("declared ABI check missed or misclassified the old name")
        outside = abi_grade("mizume", graph.parent, root / "mizume-renamed", binary)
        if outside["failed"] != {"XXH32_unseeded": 120}:
            raise ValueError("independent clients should detect the removed name only")
        gate, gate_size = graph_query(binary, graph, "review", {"base_commit":"HEAD", "section":"preservation"})
        preservation = gate["preservation"]
        if (preservation["status"] != "failed" or preservation["c_abi"] != declared["prior_c_abi"]
                or preservation["old_examples"]["total"] != 0
                or [case["category"] for case in gate["items"]] != ["c_abi"]):
            raise ValueError("the combined review should isolate the declaration failure")
        return {"internal_examples_passed": baseline_count, "boundary_fields": row["changed_fields"],
                "checked_external_clients": report["checked"]["external_clients"], "external_failures": outside["failed"],
                "declared_c_abi":declared["prior_c_abi"],"missing_symbol":declared["items"][0]["symbol"],
                "declaration_review_bytes":size,"preservation":{**preservation,"bytes":gate_size}}
    finally:
        graph.write_bytes(original)


def inspect_graph(binary, root, oracle):
    project = root / "mizume"
    graph, expected = workload(project, binary, len(oracle))
    initial = graph_checks(binary, graph)
    if [row["actual"] for row in initial[-len(expected):]] != expected or not all(row["passed"] for row in initial):
        raise ValueError("invalid prepared XXH32 examples")
    git(project, "init", "--quiet")
    (project / ".git/info/exclude").write_text(".mizume.lock\n")
    commit(project, "Preserve approved XXH32 and its examples")
    previous = abi_grade("mizume", project, root / "mizume-before", binary)
    renamed_c = rename_c_symbol(binary, graph, root, len(initial))
    _, location, _ = example_edits(graph, oracle)
    inject_graph_fault(binary, graph, location)

    scope, _ = graph_query(binary, graph, "review", {"base_commit": "HEAD", "section": "boundaries"})
    if scope["changes"]["updated"] != 1 or scope["next_after"] is not None:
        raise ValueError("expected one private edit with a finite public impact list")
    paths = []
    for export in (row["id"] for row in scope["items"] if row.get("after",{}).get("kind") == "c_export"):
        traced, size = graph_query(binary, graph, "review", {"base_commit": scope["base_commit"],
                                    "revision": scope["revision"], "section":"impact_path", "target":export})
        row, = traced["items"]
        before = row["before"]
        if (row["after"] != before or before["relation"] != "dependency"
                or before["steps"][-1]["id"] != location or before["change"] != "revised"):
            raise ValueError("the explanation should lead back to the changed private expression")
        paths.append({"route":before,"response_bytes":size})
    corrupted = graph_checks(binary, graph)
    failed = {row["requirement"]: row for row in corrupted if not row["passed"]}
    if not failed or scope["impact"]["requirements"] != len(initial):
        raise ValueError("scope omitted affected retained examples")
    abi = abi_grade("mizume", project, root / "mizume-candidate", binary)
    if not abi["failed"] or previous["failed"]:
        raise ValueError("independent C ABI grading did not distinguish the block round fault")
    declared, _ = graph_query(binary, graph, "review", {"base_commit":"HEAD", "section":"prior_c_abi"})
    if (declared["items"] or declared["prior_c_abi"] != {"original":3,"preserved":3,"removed_symbols":0,
            "changed_signatures":0,"added_symbols":0}):
        raise ValueError("the behavior change should preserve the declared C ABI")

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
    started = monotonic()
    gate, gate_size = graph_query(binary, graph, "review", {
        "base_commit":scope["base_commit"], "revision":payload["revision"], "section":"preservation",
    })
    gate_seconds = monotonic() - started
    preservation = gate["preservation"]
    if (preservation["status"] != "failed" or preservation["c_abi"] != declared["prior_c_abi"]
            or preservation["changed_retained_requirements"] != len(failed)
            or preservation["baseline_comparison"] != {**comparison, "passes_in_both":len(initial)-len(failed)}
            or preservation["old_examples"]["total"] != len(initial)
            or Counter(case["category"] for case in gate["items"]) != {"old_example":2,"retained_requirement_change":2}
            or any(case["status"] != "failed" for case in gate["items"] if case["category"] == "old_example")
            or graph.read_bytes() != recorded):
        raise ValueError("combined review missed regressions or replayed an unbounded response")
    return {"arm": "mizume", "baseline_saved": len(initial), "base_abi": previous, "candidate_abi": abi,
            "renamed_c_symbol": renamed_c, "candidate_declared_c_abi": declared["prior_c_abi"], "impact_paths":paths,
            "projected_impact": scope["impact"], "changed_boundary_ids": [row["id"] for row in scope["items"]],
            "historical_failures": len(failed), "historical_XXH32_failures": sum(
                row["requirement"] in failed for row in corrupted[-len(expected):]),
            "review_pages": count, "review_bytes": response_bytes,
            "historical_seconds": round(detailed_seconds, 6),
            "summary": {"checks": totals, "examples_shown": len(summary["items"]),
                        "bytes": summary_bytes, "seconds": round(summary_seconds, 6)},
            "paired_summary": {"comparison": comparison, "bytes": paired_bytes,
                               "seconds": round(paired_seconds, 6)},
            "preservation":{**preservation,"bytes":gate_size,"seconds":round(gate_seconds,6)}}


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


def inspect_selection(binary, root, oracle):
    symbol = "XXH32_unseeded"
    graph, _ = workload(root / "mizume", binary, len(oracle))
    project = graph.parent
    git(project, "init", "--quiet")
    (project / ".git/info/exclude").write_text(".mizume.lock\n")
    baseline = commit(project, "Preserve approved XXH32 and its examples")
    initial = graph_checks(binary, graph)
    if not all(row["passed"] for row in initial):
        raise ValueError("the selected review must start from a passing baseline")
    state = semantic_snapshot(graph)
    nodes = state["nodes"]
    target, = [node["function"] for node in nodes.values() if node.get("symbol") == symbol]
    wrapper = nodes[str(target)]
    selected = [row for row in initial if row["function"] == target]
    fixture_ids = {row["requirement"] for row in selected}
    fixture_cases = [dict(symbol=symbol, bytes=bytes(nodes[str(row["requirement"])]["inputs"][0]),
                          expected=row["expected"] & 0xffffffff) for row in selected]
    if len(fixture_cases) < 2:
        raise ValueError("the legacy public wrapper must have saved examples")
    seed = nodes[str(wrapper["result"])]["args"][-1]
    if nodes[str(seed)] != {"kind":"i32", "value":0}:
        raise ValueError("unexpected default in the archived wrapper")
    graph_query(binary, graph, "apply", {"revision": state["revision"],
        "edits": [{"op":"replace", "id":seed, "node":{"kind":"i32", "value":1}}]})
    full = graph_checks(binary, graph)
    failed = {row["requirement"] for row in full if not row["passed"]}
    if failed != fixture_ids or len(full) != len(initial):
        raise ValueError("the full internal check disagrees about the isolated default edit")
    external = abi_grade("mizume", project, root / "mizume-client", binary)
    if external["failed"] != {symbol:120}:
        raise ValueError("independent clients found a different public regression")

    timings = {"all_saved": [], "selected_prior": []}
    response_sizes = {}
    requests = {"all_saved": ("verify", {"summary": True}), "selected_prior": ("review", {
        "section":"prior_summary", "base_commit":baseline, "example_scope":"affected",
    })}
    latest = None
    for repeat in range(5):
        queries = requests if repeat % 2 == 0 else reversed(requests)
        for label in queries:
            command, payload = requests[label]
            started = monotonic()
            actual, size = graph_query(binary, graph, command, payload)
            timings[label].append(round(monotonic() - started, 6))
            response_sizes[label] = size
            if label == "selected_prior":
                latest = actual
                if ({row["id"] for row in actual["items"]} != failed or actual["prior_summary"]["failed"] != len(failed)
                        or actual["prior_summary"]["total"] != len(fixture_cases)):
                    raise ValueError("scoped verification did not find the full suite's regression")
    assert latest is not None
    if latest["example_scope"]["outside_impact"] != len(full) - len(fixture_cases):
        raise ValueError("the response did not account for unselected old examples")
    report = {"arm":"mizume", "public_failures":external["failed"], "saved_total":len(full),
              "affected_examples":latest["example_scope"], "seconds":timings, "response_bytes":response_sizes}
    yield report

    for arm, filename, old in (("rust", "src/lib.rs", "XXH32(data.cast(), length, 0)"),
                               ("cpp", "unseeded.cpp", "XXH32(data, length, 0)")):
        _, _, archive = history(arm, root / f"{arm}-archives")
        project = root / arm
        restore(MEASUREMENTS / f"integrated-maintenance-{arm}.sources", archive, project)
        source = project / filename
        original = source.read_text()
        if original.count(old) != 1:
            raise ValueError("expected exactly one call with the archived wrapper default")
        passing = build_library(arm, project, root / f"{arm}-before", binary)
        if not all(row["passed"] for row in check(passing, fixture_cases)):
            raise ValueError("the old wrapper disagrees with the shared expectations")
        source.write_text(original.replace(old, old.removesuffix("0)") + "1)"))
        library = build_library(arm, project, root / f"{arm}-client", binary)
        all_rows = check(library, oracle_examples(oracle, fixture_bytes, EXISTING))
        by_symbol = Counter(row["symbol"] for row in all_rows if not row["passed"])
        if by_symbol != external["failed"] or any(row["passed"] for row in check(library, fixture_cases)):
            raise ValueError(f"{arm} disagrees when the affected symbol is provided")
        yield {"arm":arm, "public_failures":by_symbol, "equivalent_filtered_cases":len(fixture_cases)}


def inspect_c_boundary(binary, root, oracle):
    project = root / "mizume"
    graph, _ = workload(project,binary,len(oracle))
    snapshot = json.loads(graph.read_bytes())
    exports = {node["symbol"]:(int(identifier),node) for identifier,node in snapshot["nodes"].items()
               if node["kind"] == "c_export"}
    symbol = "XXH32_unseeded"
    exported, declaration = exports[symbol]
    _, other = exports["XXH32_record"]
    if declaration["signature"] != other["signature"]:
        raise ValueError("the two real C entries must have the same declared signature")
    cases = [case for case in oracle_examples(oracle,fixture_bytes,EXISTING) if case["symbol"] == symbol]
    additions = GraphEdits(snapshot["revision"],snapshot["next_id"])
    ids = {additions.node("requirement",retained=True,statement=f"Old C entry input {index+1}",targets=[exported],
                          inputs=[list(case["bytes"])],expected_result=wrap(case["expected"]))
           for index,case in enumerate(cases)}
    additions.commit(binary,graph)
    git(project,"init","--quiet")
    (project/".git/info/exclude").write_text(".mizume.lock\n")
    base = commit(project,"Approve the public C boundary examples")
    old = graph.read_bytes()
    prior = graph_checks(binary,graph)
    if not all(check["passed"] for check in prior):
        raise ValueError("the approved revision must pass all its native observations")
    revision = snapshot["revision"]+1
    change = dict(op="replace",id=exported,node=dict(declaration,function=other["function"]))
    rejected, diagnostics = call(binary,graph,"apply",dict(revision=revision,verify=True,edits=[change]))
    if (not rejected["isError"] or {d["node"] for d in diagnostics["diagnostics"]} != ids
            or graph.read_bytes() != old):
        raise ValueError("native C requirements did not prevent a same-signature boundary redirection")
    summary_request = dict(revision=revision, diagnostics="summary", edits=[change])
    sizes = {"apply_full": len(rejected["content"][0]["text"].encode())}
    for operation, args in (
        ("apply", dict(summary_request, verify=True)),
        ("deliver", dict(summary_request, artifact="dylib", output="rejected.dylib")),
    ):
        refusal, response = call(binary, graph, operation, args)
        samples = response["diagnostics"]
        summary = samples[0]["native_failure_summary"]
        groups = summary["groups"]
        if (not refusal["isError"] or summary["total_examples"] != len(ids)
                or summary["shown_examples"] != len(samples) or len(samples) != 4
                or any(d["node"] not in ids for d in samples) or summary["omitted_groups"] != 0
                or len(groups) != 1 or groups[0]["count"] != len(ids)
                or groups[0]["function"] != other["function"] or groups[0]["c_export"] != exported
                or graph.read_bytes() != old or (project / "rejected.dylib").exists()):
            raise ValueError(f"{operation} did not preserve the native failure counts and rollback")
        sizes[f"{operation}_summary"] = len(refusal["content"][0]["text"].encode())
    receipt, _ = graph_query(binary,graph,"apply",dict(revision=revision,edits=[change]))
    changed = graph_checks(binary,graph)
    failed = [row for row in changed if not row["passed"]]
    if ({row["requirement"] for row in failed} != ids or any(row.get("c_export") != exported
            or row["function"] != other["function"] for row in failed)):
        raise ValueError("the implementation functions should still satisfy the graph-level examples")
    boundary, length = graph_query(binary,graph,"review",dict(section="preservation",base_commit=base,revision=receipt["revision"]))
    review = boundary["preservation"]
    if (review["status"] != "failed" or review["c_abi"]["preserved"] != len(exports)
            or review["baseline_comparison"]["regression"] != len(ids) or review["old_examples"]["total"] != len(ids)):
        raise ValueError("the old C examples must detect the redirection with the complete ABI preserved")
    outside = abi_grade("mizume",project,root/"redirected",binary)
    if outside["failed"] != {symbol:len(ids)}:
        raise ValueError("an independent C client did not match the Kernel's boundary results")
    state = semantic_snapshot(graph)["nodes"]
    redefined = [change]
    for row in failed:
        requirement = row["requirement"]
        redefined.extend([dict(op="set_requirement_retained",id=requirement,retained=False),
                          dict(op="replace",id=requirement,node=dict(state[str(requirement)],expected_result=row["actual"]))])
    graph.write_bytes(old)
    reply, refused = call(binary,graph,"deliver",dict(revision=revision,edits=redefined,
                          preserve_from=base,artifact="dylib",output="redefined.dylib"))
    reason = refused.get("diagnostics",[{}])[0]
    if (not reply["isError"] or reason.get("code") != "release_preservation_failed"
            or reason["release_preservation"]["checks"]["baseline_comparison"]["regression"] != len(ids)
            or graph.read_bytes() != old or (project/"redefined.dylib").exists()):
        raise ValueError("the library release did not protect old examples from rewritten expectations")
    return {"baseline":"approved XXH32 C examples","base_commit":base,"confirmed_internal_examples":len(changed)-len(failed),
            "retargeted_symbol":symbol,"replacement_symbol":other["symbol"],"declared_abi":review["c_abi"],
            "rejected_verified_edit":True,"native_failure_response_bytes":sizes,
            "preservation":review,"response_bytes":length,"independent_failures":outside["failed"],
            "redefined_expectations_rejected_at_delivery":len(ids)}


def measure_inherited_wrapper(binary, root, oracle):
    project = root / "automatic"
    graph, _ = workload(project,binary,len(oracle))
    snapshot = semantic_snapshot(graph)
    seeded, = [node["function"] for node in snapshot["nodes"].values() if node.get("symbol") == "XXH32"]
    symbol = "XXH32_default_zero"
    independent = [row for row in oracle_examples(oracle,fixture_bytes,{symbol:0}) if row["symbol"] == symbol]
    expected = {tuple(row["bytes"]):wrap(row["expected"]) for row in independent}
    references = {}
    for identifier,node in snapshot["nodes"].items():
        inputs = node.get("inputs", [])
        if (node.get("retained") and node.get("targets") == [seeded] and len(inputs) == 2
                and inputs[1] == 0 and node.get("substitute") is None):
            references.setdefault(tuple(inputs[0]),(int(identifier),node))
    if {fixture:node["expected_result"] for fixture,(_,node) in references.items()} != expected:
        raise ValueError("examples for seed zero did not match the independent fixture set")
    git(project,"init","--quiet")
    (project/".git/info/exclude").write_text(".mizume.lock\n")
    baseline = commit(project,"Approve the examples of the seeded hash")
    manual = root / "manual"
    shutil.copytree(project,manual)
    older = manual / graph.name
    compact = root / "compact"
    shutil.copytree(project, compact)
    compact_graph = compact / graph.name
    refactor = dict(op="bind_c_argument",symbol="XXH32",variant=symbol,argument=1,value=0)
    output = "wrapper.dylib"
    automatic = dict(revision=snapshot["revision"],artifact="dylib",output=output,preserve_from=baseline,
                     edits=[{**refactor,"inherit_examples":True}])
    prepared = dict(revision=snapshot["revision"],edits=[refactor])
    reply,_ = graph_query(binary,older,"apply",prepared)
    export, = [row["id"] for row in reply["inserted"]]
    explicit = dict(automatic,revision=reply["revision"],edits=[
        dict(op="derive_example",from_requirement=identifier,function=export,statement=node["statement"],
             inputs=[{"from_input":0}],expected_result=node["expected_result"],retained=True)
        for identifier,node in references.values()])
    receipts = {}
    response_bytes = {}
    for label, path, arguments in (("automatic", graph, automatic), ("manual", older, explicit),
                                    ("summary", compact_graph, dict(automatic, receipt="summary"))):
        result, receipt = call(binary, path, "deliver", arguments)
        if result["isError"]:
            raise ValueError(f"{label} could not publish its C wrapper: {receipt}")
        receipts[label] = receipt
        response_bytes[label] = len(result["content"][0]["text"].encode())
    new = receipts["automatic"]
    if new["refactorings"][0]["inherited_examples"] != len(expected):
        raise ValueError("binding carried the wrong set of retained native observations")
    inserted = {}
    for label,directory,path in (("automatic",project,graph),("manual",manual,older)):
        receipt = receipts[label]
        verified = receipt["verified_requirements"]
        state = semantic_snapshot(path)["nodes"]
        observed = {tuple(node["inputs"][0]):node["expected_result"] for identifier in verified
                    for node in [state[str(identifier)]] if node["targets"] == [export]}
        if (observed != expected or receipt["artifact"]["status"] != "published"
                or receipt["preservation"]["checks"]["status"] != "passed"
                or not all(row["passed"] for row in check(directory/output,independent))):
            raise ValueError("publication differs from the independent C conditions")
        inserted[label] = len(observed)

    short = receipts["summary"]
    expected_counts = {kind:len(new["changes"][kind]) for kind in ("added", "removed", "updated")}
    expected_counts["entry_changed"] = "entry" in new["changes"]
    if (short.get("verified_requirements_count") != len(new["verified_requirements"])
            or short.get("change_counts") != expected_counts or "verified_requirements" in short or "changes" in short
            or short["artifact"]["status"] != "published" or short["revision"] != new["revision"]
            or short["preservation"] != new["preservation"] or short["inserted"] != new["inserted"]
            or compact_graph.read_bytes() != graph.read_bytes()
            or (compact/output).read_bytes() != (project/output).read_bytes()):
        raise ValueError("the compact receipt changed the actual C release")

    guard = {**refactor,"variant":"XXH32_guarded_zero",
             "retain_delegation":"Keep forwarding all bytes to XXH32 with seed zero"}
    built,_ = graph_query(binary,graph,"apply",dict(revision=new["revision"],edits=[guard]))
    protected = built["inserted"][0]["id"]
    requirement = built["refactorings"][0]["delegation_requirement"]
    state = semantic_snapshot(graph)["nodes"]
    original = state[str(protected)]

    def retarget(function):
        return dict(op="replace",id=protected,node=dict(original,function=function))

    identical = state[str(export)]["function"]
    allowed,_ = graph_query(binary,graph,"apply",dict(revision=built["revision"],edits=[retarget(identical)]))
    other, = [node["function"] for node in state.values() if node.get("symbol") == "XXH32_record"]
    last = graph.read_bytes()
    result, refused = call(binary,graph,"apply",dict(revision=allowed["revision"],edits=[retarget(other)]))
    diagnostic = refused.get("diagnostics",[{}])[0]
    if (not result["isError"] or diagnostic.get("code") != "delegation_mismatch"
            or diagnostic.get("node") != requirement or graph.read_bytes() != last):
        raise ValueError("a recorded forwarding contract must protect the C binding without a native example")

    compact_bytes = lambda request:len(json.dumps(request,separators=(",",":")).encode())
    return {"bound_c_symbol":symbol,"base_commit":baseline,"c_examples_verified":inserted,
            "independent_c_cases":len(independent),"existing_examples":len(new["verified_requirements"])-len(expected),
            "automatic":{"requests":1,"edits":1,"argument_bytes":compact_bytes(automatic)},
            "automatic_mcp_receipts":{"full_bytes":response_bytes["automatic"],"summary_bytes":response_bytes["summary"],
                                      "verified_count":short["verified_requirements_count"],"changes":expected_counts},
            "manual_with_existing_fixture_references":{"requests":2,"edits":1+len(explicit["edits"]),
                "argument_bytes":compact_bytes(prepared)+compact_bytes(explicit)},
            "saved_forwarding":{"equivalent_wrapper_accepted":True,"other_default_rejected":True,
                                "target_c_symbol":guard["variant"],"native_examples_for_target":0}}


def measure_review_reuse(binary, root, oracle):
    project = root / "mizume"
    graph, _ = workload(project, binary, len(oracle))
    initial = graph_checks(binary, graph)
    if not all(row["passed"] for row in initial):
        raise ValueError("the archived reference examples must pass")
    git(project, "init", "--quiet")
    base = commit(project, "Approve the existing hash implementation")
    _, location, _ = example_edits(graph, oracle)
    inject_graph_fault(binary, graph, location)
    snapshot = graph.read_bytes()
    revision = json.loads(snapshot)["revision"]
    ids = [row["requirement"] for row in initial]
    if ids != sorted(ids) or len(ids) < 80:
        raise ValueError("the workload must have enough retained examples for four complete pages")
    prior = dict(base_commit=base, revision=revision, compare_baseline=True, example_scope="affected")
    calls = [dict(base_commit=base, revision=revision, section="preservation"),
             dict(prior, section="prior_summary"), dict(prior, section="prior_examples")]
    calls.extend(dict(prior, section="prior_examples", after=ids[index]) for index in (19,39,59))
    want = [0, len(ids), 20, 20, 20, 20]
    observations = {}
    timings = []
    for number in range(5):
        order = (False, True) if number % 2 == 0 else (True, False)
        seconds = {}
        for reuse in order:
            arguments = [dict(query, reuse=True) if reuse else query for query in calls]
            wire, events, reports = exchange(binary, graph, [("review", query) for query in arguments])
            if any(event["result"]["isError"] for event in events) or graph.read_bytes() != snapshot:
                raise ValueError("a read-only review failed or changed the saved revision")
            if reuse:
                actual = [report.pop("reused_native_examples") for report in reports]
                if actual != [{"baseline":n,"candidate":n} for n in want]:
                    raise ValueError(f"unexpected reuse counts: {actual}")
            label = "reused" if reuse else "executed"
            observations.setdefault(label, reports)
            if observations[label] != reports:
                raise ValueError("identical queries produced different review evidence")
            seconds[label] = round(wire["seconds"], 6)
        timings.append({"order": ["reused" if reuse else "executed" for reuse in order], "seconds": seconds})
    if observations["reused"] != observations["executed"]:
        raise ValueError("the results changed when reusing evidence")
    review = observations["executed"][0]["preservation"]
    if review["old_examples"]["total"] != len(ids) or review["baseline_comparison"]["regression"] < 1:
        raise ValueError("the retained cases did not cover the injected fault")
    return {"git_baseline":base,"retained_examples":len(ids),"regressions":review["baseline_comparison"]["regression"],
            "queries_per_session":len(calls),"reused_each_side_by_request":want,"trials":timings}


def measure_paired_replay(binary, previous, root, oracle):
    graph, _ = workload(root / "mizume", binary, len(oracle))
    project = graph.parent
    snapshot = semantic_snapshot(graph)
    nodes = snapshot["nodes"]
    old_symbol = "XXH32_unseeded"
    changed_symbol = "XXH32_record"
    targets = {node["symbol"]:node["function"] for node in nodes.values() if node["kind"] == "c_export"}
    edits = GraphEdits(snapshot["revision"], snapshot["next_id"])
    fixed_targets = {targets[old_symbol], targets[changed_symbol]}
    known = {(node["targets"][0], bytes(node["inputs"][0])) for node in nodes.values()
             if node.get("expected_result") is not None and node["targets"][0] in fixed_targets}
    for case in oracle_examples(oracle, fixture_bytes, EXISTING):
        if case["symbol"] == "XXH32":
            continue
        target = targets[case["symbol"]]
        key = (target, case["bytes"])
        if key not in known:
            known.add(key)
            edits.node("requirement", statement="Preserve the independently computed fixed-seed output",
                       targets=[target], inputs=[list(case["bytes"])], expected_result=wrap(case["expected"]),
                       retained=True)
    edits.commit(binary, graph)
    initial = graph_checks(binary, graph)
    if not all(check["passed"] for check in initial):
        raise ValueError("paired replay needs an approved starting graph")
    git(project, "init", "--quiet")
    (project / ".git/info/exclude").write_text(".mizume.lock\n")
    manifest = None
    if previous is None:
        started = monotonic()
        verified, _ = graph_query(binary, graph, "verify", {"summary":True,"export_baseline_evidence":True})
        seconds = monotonic() - started
        path = project / "native-baseline.json"
        evidence = verified["baseline_evidence"]
        path.write_text(json.dumps(evidence,separators=(",",":")))
        manifest = {"file":path.name,"bytes":path.stat().st_size,
                    "export_seconds":round(seconds,6),"passing":len(evidence["passed"])}
    baseline = commit(project, "Approve both fixed-seed hash APIs")
    snapshot = semantic_snapshot(graph)
    nodes = snapshot["nodes"]
    unchanged = [row["requirement"] for row in initial if row["function"] == targets[old_symbol]]
    changed = [row["requirement"] for row in initial if row["function"] == targets[changed_symbol]]
    seed = nodes[str(nodes[str(targets[changed_symbol])]["result"])]["args"][-1]
    if nodes[str(seed)] != {"kind":"i32","value":1} or len(unchanged) + len(changed) < len(known):
        raise ValueError("unexpected archived API contracts")
    notes = []
    for identifier in unchanged:
        case = nodes[str(identifier)]
        notes.extend([dict(op="set_requirement_retained",id=identifier,retained=False),
                      dict(op="replace",id=identifier,node=dict(case,statement=f"Preserve {old_symbol} case {identifier}"))])
    initial_graph = graph.read_bytes()
    scenarios = {}
    seed_edit = dict(op="replace",id=seed,node={"kind":"i32","value":2})
    for label, edits, regressions, failures in (
        ("requirements", notes, 0, {}),
        ("requirements_and_code", [seed_edit,*notes], len(changed), {changed_symbol:120}),
    ):
        graph.write_bytes(initial_graph)
        request = {"revision":snapshot["revision"],"edits":edits}
        _, events, replies = exchange(binary, graph, [("apply", request)])
        receipt, = replies
        if events[0]["result"]["isError"]:
            raise ValueError(receipt)
        saved = graph.read_bytes()
        request = dict(base_commit=baseline, revision=receipt["revision"], section="prior_summary",
                       compare_baseline=True, example_scope="affected")
        reports = {}
        variants = (((previous,"separate",request),(binary,"shared",request)) if previous is not None else
                    ((binary,"shared",request),(binary,"recorded",dict(request,baseline_evidence=manifest["file"]))))
        timings = {name:[] for _,name,_ in variants}
        observed_from_git = 0
        for repeat in range(5):
            for engine,name,query in variants if repeat % 2 == 0 else reversed(variants):
                started = monotonic()
                response, _ = graph_query(engine, graph, "review", query)
                timings[name].append(round(monotonic() - started, 6))
                if response.pop("shared_function_examples", 0) != (0 if name == "separate" else len(unchanged)):
                    raise ValueError("unexpected number of equivalent observations")
                if name == "recorded":
                    observed_from_git = response.pop("baseline_evidence")["used"]
                    if observed_from_git != len(unchanged) + regressions:
                        raise ValueError("the approved evidence did not cover the fixed review cohort")
                    for row in response["items"]:
                        if not row.pop("baseline_recorded"):
                            raise ValueError("the approved baseline did not mark its recorded result")
                if graph.read_bytes() != saved or reports.setdefault(name, response) != response:
                    raise ValueError("the repeated comparison changed its evidence")
        if reports["recorded" if manifest else "separate"] != reports["shared"]:
            raise ValueError("sharing observations changed the paired results")
        comparison = reports["shared"]["baseline_comparison"]
        if comparison["regression"] != regressions or comparison["passes_in_both"] != len(unchanged):
            raise ValueError("the paired comparisons must distinguish equivalence and regressions")
        client = abi_grade("mizume", project, root / label, binary)
        if client["failed"] != failures:
            raise ValueError("the independent client did not match the expected output changes")
        scenarios[label] = {
            "shared_examples":len(unchanged),"comparison":comparison,"independent_client":client,"seconds":timings,
            "normalized_review_sha256":sha256(json.dumps(reports["shared"],sort_keys=True).encode()).hexdigest(),
            **({"recorded_baseline_examples":observed_from_git} if manifest else {}),
        }
    provenance = ({"evidence":manifest} if manifest else
                  {"previous_binary_sha256":sha256(previous.read_bytes()).hexdigest()})
    return {"baseline":baseline,"scenarios":scenarios,**provenance}

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--selection", action="store_true", help="review an unchanged contract after a wrapper-only edit")
    mode.add_argument("--c-boundary", action="store_true", help="redirect one C symbol without changing its declared ABI")
    mode.add_argument("--inherit-c", action="store_true", help="inherit existing examples into a C wrapper")
    mode.add_argument("--reuse-native", action="store_true", help="compare repeated native reviews within one session")
    mode.add_argument("--compare-paired-replay", type=Path,
                      help="compare fresh paired reviews with a binary that runs both sides")
    mode.add_argument("--approved-baseline-evidence", action="store_true",
                      help="compare fresh paired reviews with an approved Git observation file")
    args = parser.parse_args()
    binary = args.binary.resolve()
    oracle, _ = reference_data()
    print(json.dumps({"binary_sha256": sha256(binary.read_bytes()).hexdigest(),
                      "independent_XXH32_examples": len(oracle)}), flush=True)
    with tempfile.TemporaryDirectory(prefix="review-xxhash-") as directory:
        root = Path(directory)
        if args.c_boundary:
            print(json.dumps(inspect_c_boundary(binary,root,oracle),sort_keys=True),flush=True)
            return
        if args.inherit_c:
            print(json.dumps(measure_inherited_wrapper(binary,root,oracle),sort_keys=True),flush=True)
            return
        if args.reuse_native:
            print(json.dumps(measure_review_reuse(binary,root,oracle),sort_keys=True),flush=True)
            return
        if args.compare_paired_replay:
            print(json.dumps(measure_paired_replay(binary,args.compare_paired_replay.resolve(),root,oracle),
                             sort_keys=True),flush=True)
            return
        if args.approved_baseline_evidence:
            print(json.dumps(measure_paired_replay(binary,None,root,oracle),sort_keys=True),flush=True)
            return
        if args.selection:
            for row in inspect_selection(binary, root, oracle):
                print(json.dumps(row, sort_keys=True), flush=True)
            return
        graph = inspect_graph(binary, root, oracle)
        print(json.dumps(graph, sort_keys=True), flush=True)
        for arm in ("rust", "cpp"):
            control = inspect_text(arm, binary, root, oracle)
            if any(control[key] != graph[key] for key in ("candidate_abi", "historical_XXH32_failures")):
                raise ValueError("the native controls disagree about the known rotation regression")
            print(json.dumps(control, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
