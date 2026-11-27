"""Select an approved XXH32 API implementation from retained examples."""
from argparse import ArgumentParser
from base64 import b64decode
from collections import Counter
import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
from subprocess import run as run_process
from tempfile import TemporaryDirectory
from time import monotonic

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.branch_merge_trials import fixture_example
from benchmarks.migration.concurrent_git import git
from benchmarks.recovery.draft_recovery import exchange
from benchmarks.recovery.history_patch_controls import history
from benchmarks.xxhash.integrated_maintenance import build_library
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.migration.migration_replay import restore
from benchmarks.native.native_example_batch_trials import semantic_snapshot, workload
from benchmarks.review.review_calibration import graph_query
from benchmarks.review.review_xxhash import review_pages
from benchmarks.xxhash.xxhash_contracts import fixture_bytes, reference_data
from benchmarks.xxhash.xxhash_examples import check, oracle_examples

NEW_SYMBOL = "XXH32_compatibility_profile"
DISPATCH_SYMBOL = "XXH32_select_profile"
WRAPPERS = {"XXH32_unseeded":0,"XXH32_record":1}


def grade(binary, arm, project, directory):
    image = build_library(arm,project,directory,binary)
    cases = oracle_examples(reference_data()[0],fixture_bytes,WRAPPERS|{NEW_SYMBOL:1})
    results = check(image,cases)
    if not all(row["passed"] for row in results):
        raise ValueError("the selected profile does not match independent native consumers")
    return dict(Counter(row["symbol"] for row in results))


def experiment(binary, work):
    graph, _ = workload(work/"application",binary,480)
    initial = json.loads(graph.read_bytes())
    nodes = initial["nodes"]
    delegate, = [node for node in nodes.values() if node.get("symbol") == "XXH32_record"]
    library, = [int(id) for id,node in nodes.items()
                if node["kind"]=="module" and delegate["function"] in node["exports"]]
    e = GraphEdits(initial["revision"],initial["next_id"])
    params = [e.node("parameter",name="data",ty="byte_view")]
    hole = e.node("hole",ty="i32")
    target = e.function("compatibility_profile",params,hole)
    e.node("module",name="application",functions=[target],exports=[target])
    symbol = e.node("c_export",symbol=NEW_SYMBOL,function=target,signature=delegate["signature"])
    from_example, expected = fixture_example(graph,1)
    seed = dict(op="derive_example", from_requirement=from_example,function=target,
                statement="Keep the previously recorded hash for this input",inputs=[dict(from_input=0)],
                expected_result=expected,retained=True)
    reply, stage = call(binary,graph,"apply",dict(revision=initial["revision"],edits=[*e.requests[1:],seed]))
    if reply["isError"]:
        raise ValueError(stage)
    before = json.loads(graph.read_bytes())
    start = monotonic()
    request = dict(op="complete_call",function=target,library=library)
    reply, result = call(binary,graph,"apply",dict(revision=stage["revision"],edits=[request]))
    seconds = monotonic()-start
    if reply["isError"]:
        raise ValueError(result)
    receipt = result["completed_call"]
    if (receipt != dict(function=target,hole=hole,callee=delegate["function"],native_trials=2)
            or len(result["verified_requirements"])!=493):
        raise ValueError(result)
    after = json.loads(graph.read_bytes())
    changed = [int(id) for id,node in before["nodes"].items() if node!=after["nodes"].get(id)]
    if changed!=[hole] or after["nodes"][str(symbol)]!=before["nodes"][str(symbol)]:
        raise ValueError("the candidate changed nodes outside the requested Hole")
    fixture, = initial["byte_fixtures"]["requirements"][str(from_example)]
    payload = b64decode(initial["byte_fixtures"]["content"][fixture["sha256"]],validate=True)
    external = grade(binary,"mizume",graph.parent,work/"native")
    return (dict(request=request,source_example=from_example,seconds=seconds,completed=receipt,
                 native_requirements=len(result["verified_requirements"]),external_calls=external,
                 changed_existing_nodes=changed), payload, expected & 0xffffffff)


def control(binary, arm, directory, payload, wanted):
    directory.mkdir()
    _, _, accepted = history(arm,directory)
    project = directory/"project"
    restore(ROOT/f"docs/measurements/integrated-maintenance-{arm}.sources",accepted,project)
    image = build_library(arm,project,directory/"before",binary)
    choices = check(image,[dict(symbol=name,bytes=payload,expected=wanted) for name in WRAPPERS])
    selected, = [row["symbol"] for row in choices if row["passed"]]
    if arm=="rust":
        path = project/"src/lib.rs"
        forwarding = f'''
#[no_mangle]
pub unsafe extern "C" fn {NEW_SYMBOL}(data: *const u8, len: usize) -> u32 {{
    unsafe {{ {selected}(data.cast(), len) }}
}}
'''
    else:
        path = project/"unseeded.cpp"
        forwarding = f'''
extern "C" XXH32_hash_t {NEW_SYMBOL}(const void *data, size_t size) {{
    return {selected}(data, size);
}}
'''
    with path.open("a") as output:
        output.write(forwarding)
    return dict(choices=choices,selected=selected,external_calls=grade(binary,arm,project,directory/"checked"))


def grade_dispatch(image, saved, changed_mode=None):
    symbol = getattr(ctypes.CDLL(str(image.resolve())), DISPATCH_SYMBOL)
    symbol.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int32)
    symbol.restype = ctypes.c_uint32
    totals = Counter()
    holdouts = Counter()
    failures = Counter()
    cases = oracle_examples(reference_data()[0], fixture_bytes, WRAPPERS)
    for row in cases:
        if row["symbol"] not in WRAPPERS:
            continue
        data, flag = row["bytes"], row["seed"]
        if symbol(data, len(data), flag) != row["expected"]:
            if flag != changed_mode:
                raise ValueError("an unaffected mode disagrees with the independent hash")
            failures[flag] += 1
            continue
        if flag == changed_mode:
            raise ValueError("a changed mode unexpectedly matches the approved hash")
        totals[flag] += 1
        if data != saved[flag]["bytes"]:
            holdouts[flag] += 1
    observed = dict(passed=dict(totals), with_other_inputs=dict(holdouts))
    if failures:
        observed["failed"] = dict(failures)
    return observed


def dispatch(binary, root):
    graph, _ = workload(root / "mizume", binary, 480)
    initial = json.loads(graph.read_bytes())
    nodes = initial["nodes"]
    wrappers = {node["symbol"]: node["function"] for node in nodes.values() if node.get("symbol") in WRAPPERS}
    library, = [int(id) for id, node in nodes.items()
                if node["kind"] == "module" and set(wrappers.values()).issubset(node["exports"])]
    saved = {}
    for flag in (0, 1):
        case, wanted = fixture_example(graph, flag)
        fixture, = initial["byte_fixtures"]["requirements"][str(case)]
        data = b64decode(initial["byte_fixtures"]["content"][fixture["sha256"]], validate=True)
        saved[flag] = {"requirement":case,"expected":wanted,"bytes":data}
    e = GraphEdits(initial["revision"], initial["next_id"])
    source = e.node("parameter", name="data", ty="byte_view")
    flag = e.node("parameter", name="recorded", ty="bool")
    hole = e.node("hole", ty="i32")
    target = e.function("select_profile", [source, flag], hole)
    native_source = e.node("parameter", name="data", ty="byte_view")
    mode, = e.parameters(["mode"])
    condition = e.binary("equal", e.read(mode), e.integer(1))
    boundary_function = e.function("dispatch_profile", [native_source, mode],
                                 e.node("call", function=target, args=[e.read(native_source), condition]))
    e.node("module", name="selector", functions=[target, boundary_function], exports=[target, boundary_function])
    boundary = e.node("c_export", symbol=DISPATCH_SYMBOL, function=boundary_function,
                      signature={"params":["const_bytes","i32"],"returns":"u32"})
    examples = [dict(op="derive_example", from_requirement=row["requirement"], function=destination,
                     statement=f"Dispatch mode {mode} matches the approved hash", retained=True,
                     inputs=[{"from_input":0}, mode_value], expected_result=row["expected"])
                for mode,row in saved.items() for destination,mode_value in ((target,bool(mode)), (boundary,mode))]
    reply, stage = call(binary, graph, "apply", dict(revision=initial["revision"], edits=[*e.requests[1:], *examples]))
    if reply["isError"]:
        raise ValueError(stage)
    operation = dict(op="complete_dispatch", function=target, library=library, flag=flag,
                     retain_delegation="Preserve both hash profiles and their selector")
    request = dict(revision=stage["revision"], edits=[operation], receipt="summary")
    started = monotonic()
    reply, result = call(binary, graph, "apply", request)
    seconds = monotonic() - started
    if reply["isError"]:
        raise ValueError(result)
    completed = result["completed_dispatch"]
    requirement = completed.pop("delegation_requirement")
    if completed != dict(function=target,hole=hole,flag=flag,when_false=wrappers["XXH32_unseeded"],
                         when_true=wrappers["XXH32_record"],candidate_functions=2,retained_examples=2):
        raise ValueError(completed)
    image = build_library("mizume", graph.parent, root / "mizume-checked", binary)
    observations = grade_dispatch(image, saved)
    before = graph.read_bytes()
    nodes = json.loads(before)["nodes"]
    body = nodes[str(nodes[str(target)]["body"])]
    condition = nodes[str(body["statements"][1])]["condition"]
    forced = dict(op="replace", id=condition, node=dict(kind="bool", value=True))
    reply, refused = call(binary, graph, "apply", dict(revision=result["revision"], edits=[forced]))
    if (not reply["isError"] or refused["diagnostics"][0]["code"] != "delegation_mismatch"
            or refused["diagnostics"][0]["node"] != requirement or graph.read_bytes() != before):
        raise ValueError("the retained dispatch contract should refuse a forced branch before running examples")
    return {"argument_bytes":len(json.dumps(request,separators=(",",":")).encode()),"complete_seconds":seconds,
            "completion":completed,"verified_requirements":result["verified_requirements_count"],
            "saved_input_bytes":{flag:len(row["bytes"]) for flag,row in saved.items()},"external":observations,
            "retained_delegation":{"id":requirement,"forced_branch":refused["diagnostics"][0]["code"]}}, saved


def dispatch_control(binary, arm, directory, saved):
    directory.mkdir()
    _, _, accepted = history(arm, directory)
    project = directory / "project"
    restore(ROOT / f"docs/measurements/integrated-maintenance-{arm}.sources", accepted, project)
    image = build_library(arm, project, directory / "before", binary)
    choices = {}
    for flag, case in saved.items():
        checked = check(image, [dict(symbol=name, bytes=case["bytes"], expected=case["expected"] & 0xffffffff)
                                for name in WRAPPERS])
        choices[flag], = [result["symbol"] for result in checked if result["passed"]]
    default, recorded = choices[0], choices[1]
    if arm == "rust":
        path = project / "src/lib.rs"
        adapter = f'''
#[no_mangle]
pub unsafe extern "C" fn {DISPATCH_SYMBOL}(data: *const u8, length: usize, recorded: i32) -> u32 {{
    unsafe {{ if recorded == 1 {{ {recorded}(data.cast(), length) }} else {{ {default}(data.cast(), length) }} }}
}}
'''
    else:
        path = project / "unseeded.cpp"
        adapter = f'''
extern "C" XXH32_hash_t {DISPATCH_SYMBOL}(const void *data, size_t length, int32_t recorded) {{
    return recorded == 1 ? {recorded}(data, length) : {default}(data, length);
}}
'''
    with path.open("a") as output:
        output.write(adapter)
    library = build_library(arm, project, directory / "checked", binary)
    return dict(choices=choices, external=grade_dispatch(library, saved))


def review_dispatch(binary, before_binary, root, completion, saved):
    project = root / "mizume"
    graph = project / "solution.spg.json"
    target = completion["function"]
    snapshot = semantic_snapshot(graph)
    original_hash, = [node["function"] for node in snapshot["nodes"].values() if node.get("symbol") == "XXH32"]
    cases = {False: [], True: []}
    edits = GraphEdits(snapshot["revision"], snapshot["next_id"])
    for id, node in snapshot["nodes"].items():
        if node.get("targets") != [original_hash] or not node.get("retained") or node.get("substitute"):
            continue
        if not node["statement"].startswith("Upstream XXH32 "):
            continue
        inputs = node.get("inputs", [])
        if len(inputs) != 2 or inputs[1] not in (0, 1):
            continue
        flag = bool(inputs[1])
        cases[flag].append(edits.next_id)
        edits.next_id += 1
        edits.requests.append(dict(op="derive_example", from_requirement=int(id), function=target,
                                   statement=f"Retain published case {id}", inputs=[{"from_input":0}, flag],
                                   expected_result=node["expected_result"], retained=True))
    edits.commit(binary, graph)
    old, _ = graph_query(binary, graph, "verify", {})
    failures = [row["requirement"] for row in old["function_checks"] if not row["passed"]]
    if failures or any(len(ids) != 120 for ids in cases.values()):
        raise ValueError(f"unexpected expanded baseline: case counts={[len(group) for group in cases.values()]}, failures={failures}")
    git(project, "init", "--quiet")
    git(project, "add", "--", graph.name)
    git(project, "commit", "--quiet", "-m", "Approve both saved dispatch routes")
    reference = git(project, "rev-parse", "HEAD").stdout.strip()
    approved = graph.read_bytes()
    snapshot = semantic_snapshot(graph)
    nodes = snapshot["nodes"]
    wrapper = nodes[str(completion["when_true"])]
    fixed = nodes[str(wrapper["result"])]["args"][-1]
    if nodes[str(fixed)] != {"kind":"i32","value":1}:
        raise ValueError("the selected source wrapper should use seed one")
    change = dict(op="replace", id=fixed, node=dict(kind="i32", value=2))
    applied,_ = graph_query(binary, graph, "apply", dict(revision=snapshot["revision"], edits=[change]))
    conditions, _ = graph_query(binary, graph, "verify", {})
    failed = {row["requirement"] for row in conditions["function_checks"] if not row["passed"]}
    if not set(cases[True]).issubset(failed) or set(cases[False]).intersection(failed):
        raise ValueError("a fault in the true branch must leave every false case unchanged")
    artifact = build_library("mizume", project, root / "fault-trial", binary)
    external = grade_dispatch(artifact, saved, changed_mode=1)
    query = dict(base_commit=reference, revision=applied["revision"], section="prior_summary",
                 compare_baseline=True, example_scope="affected")
    binaries = {"graph_scope":before_binary, "proven_branch":binary}
    results = {}
    trials = []
    for repetition in range(5):
        order = tuple(binaries) if repetition % 2 == 0 else tuple(reversed(binaries))
        trial = {}
        for mode in order:
            start = monotonic()
            report, _ = graph_query(binaries[mode], graph, "review", query)
            trial[mode] = round(monotonic() - start, 6)
            results.setdefault(mode, report)
            if report != results[mode] or report["baseline_comparison"]["regression"] != len(failed):
                raise ValueError("affected historical checks disagreed with the separate full verification")
        trials.append(dict(order=order, seconds=trial))
    old_scope = results["graph_scope"]["example_scope"]
    new_scope = results["proven_branch"]["example_scope"]
    if old_scope["selected"] - new_scope["selected"] != new_scope["unchanged_dispatch_examples"]:
        raise ValueError("the reported branch impact did not account for the selection difference")
    full = {row["requirement"]:row for row in conditions["function_checks"]}
    for mode, executable in binaries.items():
        reviewed = {}
        pages = review_pages(executable, graph, "prior_examples", base_commit=reference,
                             revision=applied["revision"], compare_baseline=True, example_scope="affected")
        for report, _ in pages:
            for row in report["items"]:
                id = row["id"]
                comparison = "regression" if id in failed else "passes_in_both"
                observed = {key:value for key,value in full[id].items() if key not in ("requirement","passed")}
                if row["comparison"] != comparison or row["observation"] != observed:
                    raise ValueError((mode, id, row["comparison"], comparison, row["observation"], observed))
                reviewed[id] = row["comparison"]
        if (len(reviewed) != results[mode]["example_scope"]["selected"]
                or {id for id, verdict in reviewed.items() if verdict == "regression"} != failed):
            raise ValueError(f"{mode} did not report the same failing requirements as full verification")
    verification = {}
    for mode, executable in binaries.items():
        graph.write_bytes(approved)
        request = dict(revision=snapshot["revision"], edits=[change])
        verify = ("verify", dict(reuse=True))
        _, events, reports = exchange(executable, graph, [verify, ("apply", request), verify])
        if any(event["result"]["isError"] for event in events) or reports[2]["function_checks"] != list(full.values()):
            raise ValueError("session verification did not preserve all full-run results")
        verification[mode] = reports[2]["reused_function_checks"]
    if verification["proven_branch"] - verification["graph_scope"] != new_scope["unchanged_dispatch_examples"]:
        raise ValueError("branch-specific reuse must keep the full verdict and reuse the same unaffected examples")
    return {"binaries":{name:sha256(path.read_bytes()).hexdigest() for name,path in binaries.items()},
            "full_candidate_cases":len(conditions["function_checks"]),"regressions":len(failed),
            "regression_ids_sha256":sha256(json.dumps(sorted(failed)).encode()).hexdigest(),
            "scopes":{mode:report["example_scope"] for mode,report in results.items()},
            "independent_consumer":external,"trials":trials,"session_function_checks_reused":verification}


def api_examples(binary, work):
    graph, _ = workload(work / "application", binary, 480)
    snapshot = json.loads(graph.read_bytes())
    exports = {node["symbol"]: int(id) for id, node in snapshot["nodes"].items()
               if node.get("kind") == "c_export"}
    edits = []
    fixtures = set()
    results = {}
    for name, seed in WRAPPERS.items():
        requirement, expected = fixture_example(graph, seed)
        results[name] = expected
        fixture, = snapshot["byte_fixtures"]["requirements"][str(requirement)]
        fixtures.add(fixture["sha256"])
        edits.append(dict(
            op="derive_example", from_requirement=requirement, function=exports[name],
            statement="Keep the approved hash of this payload", inputs=[{"from_input": 0}],
            expected_result=expected, retained=True,
        ))
    digest, = fixtures

    reply, receipt = call(binary, graph, "apply", dict(
        revision=snapshot["revision"], verify=True, receipt="summary", edits=edits,
    ))
    if reply["isError"] or receipt["verified_requirements_count"] != 494:
        raise ValueError(receipt)
    current = json.loads(graph.read_bytes())
    example, = (int(id) for id, node in current["nodes"].items()
                if int(id) >= snapshot["next_id"] and node.get("targets") == [exports["XXH32_record"]])
    query = dict(view="public_c_api", names=list(WRAPPERS), case=dict(from_requirement=example))
    reply, report = call(binary, graph, "overview", query)
    statuses = {row["symbol"]: row["saved_example"]["status"] for row in report.get("exports", [])}
    if reply["isError"] or statuses != {"XXH32_record": "matches", "XXH32_unseeded": "differs"}:
        raise ValueError(report)
    alternative = dict(query, case=dict(from_requirement=example, expected_result=results["XXH32_unseeded"]))
    reply, changed = call(binary, graph, "overview", alternative)
    statuses = {row["symbol"]: row["saved_example"]["status"] for row in changed.get("exports", [])}
    if reply["isError"] or statuses != {"XXH32_record": "differs", "XXH32_unseeded": "matches"}:
        raise ValueError(changed)
    payload = b64decode(snapshot["byte_fixtures"]["content"][digest], validate=True)

    def encoded_bytes(value):
        return len(json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode())

    return dict(query=query, response=report, query_bytes=encoded_bytes(query),
                response_bytes=encoded_bytes(report), payload_bytes=len(payload),
                byte_array_bytes=encoded_bytes(list(payload)),
                alternative=dict(query=alternative, response=changed, query_bytes=encoded_bytes(alternative)),
                verified_requirements=receipt["verified_requirements_count"])


def alias_example(binary, root):
    projection = api_examples(binary, root)
    graph = root / "application" / "solution.spg.json"
    case = projection["query"]["case"]
    state = json.loads(graph.read_bytes())
    example = str(case["from_requirement"])
    fixture, = state["byte_fixtures"]["requirements"][example]
    payload = b64decode(state["byte_fixtures"]["content"][fixture["sha256"]], validate=True)
    expected = state["nodes"][example]["expected_result"] & 0xffffffff
    symbol = "XXH32_exported_case"
    request = dict(module="hash", names=list(WRAPPERS), case=case, symbol=symbol)
    reply, receipt = call(binary, graph, "alias_c_export", request)
    if reply["isError"] or receipt["status"] != "applied" or receipt["verified_requirements_count"] != 494:
        raise ValueError(receipt)
    artifact = build_library("mizume", graph.parent, root / "alias-native", binary)
    rows = check(artifact, [
        dict(symbol=name, bytes=payload, expected=expected) for name in (symbol, "XXH32_record")
    ])
    if not all(row["passed"] for row in rows):
        raise ValueError(rows)
    return dict(request=request, receipt=receipt, native=rows)


def probe_api_example(binary, root, *, retain=False):
    projection = api_examples(binary, root)
    graph = root / "application" / "solution.spg.json"
    snapshot = json.loads(graph.read_bytes())
    source, = [node for node in snapshot["nodes"].values() if node.get("symbol") == "XXH32_unseeded"]
    name = "XXH32_probe_target"
    reply, inserted = call(binary, graph, "apply", dict(revision=snapshot["revision"],
        edits=[dict(op="insert", node=dict(source, symbol=name))]))
    if reply["isError"]:
        raise ValueError(inserted)
    revision, target = inserted["revision"], inserted["inserted"][0]["id"]
    before = graph.read_bytes()
    results = {}
    cases = dict(matching=projection["alternative"]["query"]["case"], differing=projection["query"]["case"])
    for expected, case in cases.items():
        selector = dict(view="public_c_api", names=[name], case=case, case_decision=True)
        listed, saved = call(binary, graph, "overview", selector)
        if listed["isError"] or saved["status"] != "unrecorded":
            raise ValueError(saved)
        request = dict(api_case=dict(target=target, revision=revision, case=case))
        reply, observation = call(binary, graph, "verify", request)
        result = {"case_index":0, "status":"matches"} if expected == "matching" else {
            "case_index":0, "status":"differs", "actual_result":cases["matching"]["expected_result"],
        }
        if reply["isError"] or observation != dict(revision=revision, target=target, status="checked", cases=[result]):
            raise ValueError(observation)
        results[expected] = dict(saved=saved, request=request, result=observation)
    if graph.read_bytes() != before:
        raise ValueError("observing a case changed the saved program")
    report = dict(observation_preserved_snapshot=True, payload_bytes=projection["payload_bytes"], observations=results)
    if retain:
        case = cases["matching"]
        request = dict(revision=revision, verify=True, receipt="summary", edits=[dict(
            op="derive_example", function=target, statement="Keep the approved unseeded hash", retained=True, **case,
        )])
        reply, receipt = call(binary, graph, "apply", request)
        if (reply["isError"] or receipt["revision"] != revision + 1
                or receipt["verified_requirements_count"] != 495):
            raise ValueError(receipt)
        saved, = receipt["inserted"]
        query = dict(view="public_c_api", names=[name], case=case, case_decision=True)
        reply, selection = call(binary, graph, "overview", query)
        if (reply["isError"] or selection["status"] != "unique"
                or selection["entry"]["saved_example"] != dict(status="matches", id=saved["id"])):
            raise ValueError(selection)
        report["approved"] = dict(request=request, receipt=receipt, selection=selection,
                                  request_bytes=len(json.dumps(request, separators=(",", ":")).encode()))
    return report


def observe_native_reference(binary, root):
    graph, _ = workload(root / "application", binary, 0)
    state = json.loads(graph.read_bytes())
    target, = [int(id) for id, node in state["nodes"].items() if node.get("symbol") == "XXH32"]
    length, offset, seed = 1_048_576, 0, 1
    expected = reference_data()[0][length, offset, seed]
    payload = bytes(fixture_bytes(length, offset))
    edits = GraphEdits(state["revision"], state["next_id"])
    saved = edits.node("requirement", statement="Keep the pinned XXH32 result", targets=[target],
                       retained=True, inputs=[list(payload),seed], expected_result=expected)
    edits.commit(binary, graph)
    before = graph.read_bytes()
    assert json.loads(before)["format"] == 2 and len(payload) == length
    artifact = build_library("mizume", graph.parent, root / "captured-library", binary)
    header = graph.parent / "public.h"
    response, created = call(binary, graph, "build", dict(artifact="c_header", output=header.name))
    assert not response["isError"], created
    manifest = root / "input.json"
    command = [binary,"observe-library",graph,artifact,header,manifest]

    def observe(probe):
        request = json.dumps(probe, separators=(",", ":")).encode()
        manifest.write_bytes(request)
        result = run_process(command, cwd=root, capture_output=True, timeout=60)
        assert result.returncode == 0, (result.stderr, result.stdout[:2048])
        return len(request), json.loads(result.stdout)

    reference = dict(from_requirement=saved)
    statement = f"Observe the result and output for the saved input in requirement {saved}"
    bytes_stated, explicit = observe(dict(export=target, cases=[dict(statement=statement, inputs=[list(payload), seed])]))
    bytes_referenced, indirect = observe(dict(export=target, cases=[reference]))
    assert explicit == indirect and graph.read_bytes() == before
    row, = indirect["cases"]
    assert row["expected_result"] == expected
    assert bytes(row["inputs"][0]) == payload and row["inputs"][1] == seed

    too_many = dict(export=target, cases=[reference,reference])
    manifest.write_text(json.dumps(too_many))
    refused = run_process(command, cwd=root, capture_output=True, timeout=15)
    assert refused.returncode == 1 and json.loads(refused.stdout)["diagnostics"][0]["code"] == "invalid_library_observations"
    assert graph.read_bytes() == before
    return dict(binary_sha256=sha256(binary.read_bytes()).hexdigest(), input_bytes=len(payload),
                source_requirement=saved, export=target, explicit_request_bytes=bytes_stated,
                reference_request_bytes=bytes_referenced, result=row["expected_result"],
                equivalent_proposals=True, aggregate_budget_preserved=True,
                native_timeout_ms=int(os.environ.get("MIZUME_NATIVE_TIMEOUT_MS", "2000")))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary",type=Path,default=ROOT/"target/release/mizume")
    parser.add_argument("--dispatch", action="store_true", help="select two functions using both values of a flag")
    parser.add_argument("--api-examples", action="store_true", help="compare APIs using a saved 1 MiB input by ID")
    parser.add_argument("--alias-example", action="store_true", help="commit a verified alias from that saved input")
    parser.add_argument("--probe-api-example", action="store_true", help="run a saved input at an uncovered API")
    parser.add_argument("--retain-api-example", action="store_true", help="verify and store the approved API case by input reference")
    parser.add_argument("--observe-native-reference", action="store_true",
                        help="compare recording 1 MiB by literal input and by retained example")
    parser.add_argument("--compare-dispatch-review", type=Path, metavar="BEFORE",
                        help="compare branch-specific example selection with a binary using whole graph scope")
    args = parser.parse_args()
    with TemporaryDirectory() as temp:
        root = Path(temp)
        binary = args.binary.resolve()
        if args.observe_native_reference:
            print(json.dumps(observe_native_reference(binary, root), indent=2))
            return
        if args.alias_example:
            print(json.dumps(alias_example(binary, root), indent=2))
            return
        if args.api_examples:
            print(json.dumps(api_examples(binary, root), indent=2))
            return
        if args.probe_api_example or args.retain_api_example:
            print(json.dumps(probe_api_example(binary, root, retain=args.retain_api_example), indent=2))
            return
        if args.compare_dispatch_review is not None:
            assembled, saved = dispatch(binary, root)
            result = review_dispatch(binary, args.compare_dispatch_review.resolve(), root, assembled["completion"], saved)
            print(json.dumps(result, indent=2, sort_keys=True))
            return
        if args.dispatch:
            mizume, saved = dispatch(binary, root)
            controls = {arm:dispatch_control(binary, arm, root / arm, saved) for arm in ("rust", "cpp")}
            print(json.dumps(dict(binary_sha256=sha256(binary.read_bytes()).hexdigest(),mizume=mizume,controls=controls),indent=2))
            return
        mizume, payload, wanted = experiment(binary,root)
        controls = {arm:control(binary,arm,root/arm,payload,wanted) for arm in ("rust","cpp")}
        print(json.dumps(dict(binary_sha256=sha256(binary.read_bytes()).hexdigest(),mizume=mizume,
                              input_bytes=len(payload),controls=controls),indent=2))


if __name__=="__main__":
    main()
