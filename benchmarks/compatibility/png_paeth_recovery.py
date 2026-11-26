"""Repair a Paeth tie regression missed by the original libpng examples."""

from argparse import ArgumentParser
from contextlib import suppress
from hashlib import sha256
from itertools import product
import json
import os
from pathlib import Path
import signal
from subprocess import PIPE, Popen, TimeoutExpired, check_output
from tempfile import TemporaryDirectory
from time import monotonic

from benchmarks.compatibility.png_paeth_recovery_controls import full_domain
from benchmarks.compatibility.png_paeth_selection import (
    SAVED, VALUES, approved_program, c_export, decode_predictor, implementation, reference,
)
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.native.native_format import library_name
from benchmarks.qoi.qoi_module_proofs import checkpoint
from benchmarks.qoi.qoi_record_proof import checked
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.recovery.literal_repair_replay import call


def protection(function, commit):
    return dict(op="insert", node=dict(kind="requirement", statement="Keep the accepted result",
                                      targets=[function], retained=True, preserve_result_from=commit))


def setup(binary, graph, oracle, clients):
    normalize, absolute, _, _ = approved_program(binary, graph)
    state = json.loads(graph.read_bytes())
    edit = GraphEdits(state["revision"], state["next_id"])
    function = implementation(edit, "paeth", normalize, absolute, False)
    edit.node("module", name="pixels", functions=[function], exports=[function])
    abi = edit.node("c_export", symbol="paeth", function=function, arity=3)
    for inputs in SAVED:
        expected = decode_predictor(oracle, *inputs)
        for scope in (function, abi):
            edit.node("requirement", statement="Keep the observed libpng result", targets=[scope],
                      retained=True, inputs=list(inputs), expected_result=expected)
    wrappers = []
    for offset in range(clients):
        name = f"paeth_client_{offset:03d}"
        params = edit.parameters(("left", "above", "upper_left"))
        call_result = edit.node("call", function=function, args=[edit.read(p) for p in params])
        adjustment = edit.integer(offset)
        wrapper = edit.function(name, params, edit.binary("add", call_result, adjustment))
        edit.node("c_export", symbol=name, function=wrapper, arity=3)
        wrappers.append((name, wrapper, adjustment))
    scope = None
    if wrappers:
        functions = [wrapper for _, wrapper, _ in wrappers]
        scope = edit.node("module", name="clients", functions=functions, exports=functions)
    edit.commit(binary, graph)
    approval = checkpoint(graph, "Approve the public Paeth implementation"
                          + (" and callers" if wrappers else ""))
    conditions = [protection(function, approval)]
    if scope is not None:
        conditions.append(protection(scope, approval))
    released = checked(binary, graph, "deliver", dict(revision=2, edits=conditions,
                       artifact="dylib", output=library_name("accepted"), preserve_from=approval))
    requirements = [item["id"] for item in released["inserted"]]
    accepted = checkpoint(graph, "Keep the public function result for all inputs")
    return function, abi, requirements, released["revision"], approval, accepted, wrappers


def mutations(graph, function):
    nodes = json.loads(graph.read_bytes())["nodes"]

    def node(identifier):
        return nodes[str(identifier)]

    *_, gradient, _da, _db, _dc, _predictor, choose_above, _choose_left = node(node(function)["body"])["statements"]
    above = node(choose_above)["condition"]
    tie = node(above)["right"]
    addition = node(node(gradient)["value"])["left"]
    assert node(above)["op"] == "or" and node(tie)["op"] == "equal"
    assert node(addition)["op"] == "add"
    issue = dict(op="replace", id=tie, node=dict(node(tie), op="less_than"))
    reorder = dict(op="replace", id=addition, node=dict(node(addition),
                   left=node(addition)["right"], right=node(addition)["left"]))
    return issue, reorder


def verify_restoration(binary, before, root, clients):
    oracle, version = reference(root)
    graph = root / "paeth.spg.json"
    function, abi, requirements, revision, approval, accepted, wrappers = setup(binary, graph, oracle, clients)
    requirement = requirements[0]
    issue, reorder = mutations(graph, function)
    initial = json.loads(graph.read_bytes())["nodes"]
    fault = checked(binary, graph, "apply", dict(revision=revision, edits=[issue, reorder]))
    broken = graph.read_bytes()
    anchor = checkpoint(graph, "Save a missed tie plus a valid reordering of the sum")
    if not wrappers:
        control = checked(binary, graph, "verify", {"summary": True})
        if control["failed"] or control["result_equivalence_summary"]["different"] != 1:
            raise ValueError(("fixtures must pass while the proof fails", control))
    checked(binary, graph, "build", dict(artifact="dylib", output=library_name("broken")))
    original = c_export(root / library_name("accepted"))
    faulty = c_export(root / library_name("broken"))
    if any(faulty(*case) != original(*case) for case in SAVED):
        raise ValueError("the established samples detect the fault")
    if faulty(0, 3, 1) != 1 or decode_predictor(oracle, 0, 3, 1) != 3:
        raise ValueError("the injected tie must change the published result")
    request = dict(revision=fault["revision"])
    previous = None
    if before:
        reply, refused = call(before, graph, "recover", request)
        if not reply["isError"] or graph.read_bytes() != broken:
            raise ValueError(("the affine-only processor must leave Paeth untouched", refused))
        previous = refused["diagnostics"][0]["code"]
    start = monotonic()
    repaired = checked(binary, graph, "recover", request)
    elapsed = monotonic() - start
    if (repaired["anchor_commit"] != anchor or repaired["reference_commit"] != approval
            or repaired["restored_expression"] != dict(requirement=requirement, function=function,
                                                       node=issue["id"], candidates=1)
            or repaired["verified_result_equivalence"] != requirements
            or len(repaired["verified_requirements"]) != len(SAVED) * 2):
        raise ValueError(("unexpected recovery receipt", repaired))
    nodes = json.loads(graph.read_bytes())["nodes"]
    if nodes != dict(initial, **{str(reorder["id"]): reorder["node"]}) or nodes[str(abi)] != initial[str(abi)]:
        raise ValueError("the restoration did not preserve the independent edit or public ABI")
    report = checked(binary, graph, "deliver", dict(revision=repaired["revision"], edits=[],
                                                      artifact="dylib", output=library_name("repaired"), preserve_from=accepted))
    if report["artifact"]["status"] != "published":
        raise ValueError(report)
    result = c_export(root / library_name("repaired"))
    observed = 0
    mismatches = 0
    for inputs in product(VALUES, repeat=3):
        expected = decode_predictor(oracle, *inputs)
        mismatches += int(faulty(*inputs) != expected)
        if result(*inputs) != expected or original(*inputs) != expected:
            raise ValueError(("independent native result differs", inputs))
        observed += 1
    domain = full_domain(root)
    exhaustive_mismatches = domain(faulty)
    if not mismatches or not exhaustive_mismatches or domain(original) or domain(result):
        raise ValueError("the exhaustive native control did not single out the regression")
    measured = dict(libpng=version, prior_processor=previous, approved_commit=approval,
                    restored_expression=repaired["restored_expression"], preserved_expression=reorder["id"],
                    saved_inputs=len(SAVED), native_requirements=len(repaired["verified_requirements"]),
                    external_observations=observed, faulty_mismatches=mismatches,
                    exhaustive_inputs=256**3, exhaustive_faulty_mismatches=exhaustive_mismatches,
                    recovery_seconds=round(elapsed, 6))
    if wrappers:
        observations = 0
        for offset, (name, _, _) in enumerate(wrappers):
            maintained = c_export(root / library_name("repaired"), name)
            unrepaired = c_export(root / library_name("broken"), name)
            for inputs in (*SAVED, (0, 3, 1)):
                expected = decode_predictor(oracle, *inputs) + offset
                wrong = 1 + offset if inputs == (0, 3, 1) else expected
                if maintained(*inputs) != expected or unrepaired(*inputs) != wrong:
                    raise ValueError(("unexpected dependent C observation", name, inputs))
                observations += 1
        measured["clients"] = dict(public_count=len(wrappers), observations=observations,
                                   wrong_at_tie=len(wrappers), proof_requirements=requirements)
        _, last_function, last_adjustment = wrappers[-1]
        changes = [issue, dict(op="replace", id=last_adjustment, node=dict(kind="i32", value=len(wrappers)))]
        conflict = checked(binary, graph, "apply", dict(revision=report["revision"], edits=changes))
        checkpoint(graph, "Add an independent client regression")
        unchanged = graph.read_bytes()
        reply, refused = call(binary, graph, "recover", dict(revision=conflict["revision"]))
        reason = refused["diagnostics"][0]
        if (not reply["isError"] or reason["code"] != "result_equivalence_failed"
                or reason["result_equivalence"]["function"] != last_function
                or reason["node"] != requirements[1] or graph.read_bytes() != unchanged):
            raise ValueError(("a second client fault must prevent recovery", refused))
        measured["rejected_independent_client_fault"] = dict(code=reason["code"],
                function=last_function, requirement=requirements[1])
    return measured


def reject_unsafe_choice(binary, directory, conflict):
    directory.mkdir()
    graph = directory / "ambiguous.spg.json"
    edit = GraphEdits()
    value, = edit.parameters(["value"])
    left, right = edit.integer(0), edit.integer(int(conflict))
    expression = edit.binary("multiply", edit.read(value), edit.binary("multiply", left, right))
    function = edit.function("product", [value], expression)
    edit.node("module", name="math", functions=[function], exports=[function])
    edit.node("requirement", statement="Keep the single observed case", targets=[function],
              retained=True, inputs=[0], expected_result=0)
    edit.commit(binary, graph)
    git(directory, "init", "--quiet")
    approval = checkpoint(graph, "Approve a zero product")
    accepted = checked(binary, graph, "apply", dict(revision=1, edits=[protection(function, approval)]))
    if conflict:
        guard = dict(kind="requirement", statement="New work still requires a nonzero result",
                     targets=[function], retained=True, inputs=[1], expected_result=1)
        edits = [dict(op="replace", id=left, node=dict(kind="i32", value=1)),
                 dict(op="insert", node=guard)]
    else:
        edits = [dict(op="replace", id=node, node=dict(kind="i32", value=1)) for node in (left, right)]
    fault = checked(binary, graph, "apply", dict(revision=accepted["revision"], edits=edits))
    checkpoint(graph, "Keep the conflicting requirements or equivalent reversals")
    broken = graph.read_bytes()
    reply, refused = call(binary, graph, "recover", dict(revision=fault["revision"]))
    [reason] = refused["diagnostics"]
    code = "function_example_failed" if conflict else "no_unique_expression_recovery"
    if not reply["isError"] or reason["code"] != code or graph.read_bytes() != broken:
        raise ValueError(("an ambiguous or conflicting repair must not be committed", refused))
    if not conflict and reason["result_equivalence"] != dict(passing=[left, right], unresolved=[]):
        raise ValueError(("both repairs must prove the original result", refused))
    return reason


def traced_recovery(binary, graph, revision, tracker, solver, budget):
    log = graph.parent / "solver-launches.log"
    log.write_text("")
    environment = dict(os.environ, MIZUME_Z3=str(tracker), MIZUME_SOLVER_BINARY=str(solver),
                       MIZUME_SOLVER_LOG=str(log))
    request = json.dumps(dict(revision=revision))
    start = monotonic()
    with Popen([binary, "call", graph, "recover", request], cwd=graph.parent,
               env=environment, stdout=PIPE, stderr=PIPE, start_new_session=True) as process:
        try:
            output, errors = process.communicate(timeout=budget)
        except TimeoutExpired:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            status, reply = "budget_exhausted", {}
        else:
            reply = json.loads(output)
            if process.returncode == 0:
                status = "repaired"
            elif process.returncode == 1 and reply["diagnostics"][0]["code"] == "result_equivalence_failed":
                status = "retained_proofs_failed"
            else:
                raise ValueError((process.returncode, reply, errors.decode(errors="replace")))
    report = dict(status=status, z3_launches=len(log.read_text().splitlines()),
                  seconds=round(monotonic() - start, 3), budget_seconds=budget)
    return report, reply


def profile_recovery(binary, before, root, solver):
    tracker = root / "count-z3"
    tracker.write_text('#!/bin/sh\nprintf "x\\n" >> "$MIZUME_SOLVER_LOG"\nexec "$MIZUME_SOLVER_BINARY" "$@"\n')
    tracker.chmod(0o700)
    oracle, version = reference(root)
    profile = []
    for clients in (4, 32, 200):
        project = root / str(clients)
        project.mkdir()
        graph = project / "paeth.spg.json"
        function, _, obligations, revision, approval, _, _ = setup(binary, graph, oracle, clients)
        edits = list(mutations(graph, function))
        fault = checked(binary, graph, "apply", dict(revision=revision, edits=edits))
        anchor = checkpoint(graph, "Keep the Paeth regression in the same public clients")
        saved = graph.read_bytes()
        old, _ = traced_recovery(before, graph, fault["revision"], tracker, solver,
                                 100 if clients == 200 else 95)
        if old["status"] == "repaired" or graph.read_bytes() != saved:
            raise ValueError(("the earlier processor must leave the failing snapshot unchanged", old))
        new, receipt = traced_recovery(binary, graph, fault["revision"], tracker, solver, 30)
        if (new["status"] != "repaired" or receipt["anchor_commit"] != anchor
                or receipt["restored_expression"]["function"] != function
                or receipt["verified_result_equivalence"] != obligations
                or len(receipt["verified_requirements"]) != 2 * len(SAVED)):
            raise ValueError(("profiled recovery must verify the function and every client", new, receipt))
        profile.append(dict(clients=clients, reference_commit=approval, faulty_snapshot_sha256=sha256(saved).hexdigest(),
                            previous=old, current=new))
    return dict(runs=profile, libpng=version,
                z3=check_output([solver, "--version"], text=True, timeout=5).strip())


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--before", type=Path)
    parser.add_argument("--clients", type=int, default=0, help="also keep this many public consumers")
    parser.add_argument("--solver-profile", action="store_true", help="count solver launches at three sizes")
    args = parser.parse_args()
    solver = os.environ.get("MIZUME_Z3")
    if args.solver_profile and (not args.before or args.clients or not solver or not Path(solver).is_absolute()):
        parser.error("--solver-profile requires --before and an absolute MIZUME_Z3 path")
    if not 0 <= args.clients <= 200 or (args.before and args.clients > 4):
        parser.error("choose 0 to 200 clients, or up to 4 with the preceding processor")
    binary = args.binary.resolve()
    before = args.before.resolve() if args.before else None
    with TemporaryDirectory(prefix="mizume-png-paeth-recovery-") as temp:
        root = Path(temp)
        if args.solver_profile:
            report = profile_recovery(binary, before, root, Path(solver))
        else:
            report = verify_restoration(binary, before, root, args.clients)
            report["rejected_ambiguity"] = reject_unsafe_choice(binary, root / "ambiguous", False)
            report["rejected_other_contract"] = reject_unsafe_choice(binary, root / "conflict", True)
    report["processor_sha256"] = sha256(binary.read_bytes()).hexdigest()
    if before:
        report["prior_processor_sha256"] = sha256(before.read_bytes()).hexdigest()
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
