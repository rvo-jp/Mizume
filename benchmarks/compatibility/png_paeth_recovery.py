"""Repair a Paeth tie regression missed by the original libpng examples."""

from argparse import ArgumentParser
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from benchmarks.compatibility.png_paeth_recovery_controls import full_domain
from benchmarks.compatibility.png_paeth_selection import (
    SAVED, VALUES, approved_program, c_export, decode_predictor, implementation, reference,
)
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.qoi.qoi_module_proofs import checkpoint
from benchmarks.qoi.qoi_record_proof import checked
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.recovery.literal_repair_replay import call


def protection(function, commit):
    return dict(op="insert", node=dict(kind="requirement", statement="Keep the accepted result",
                                      targets=[function], retained=True, preserve_result_from=commit))


def setup(binary, graph, oracle):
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
    edit.commit(binary, graph)
    approval = checkpoint(graph, "Approve the public Paeth implementation")
    issue = protection(function, approval)
    released = checked(binary, graph, "deliver", dict(revision=2, edits=[issue],
                       artifact="dylib", output="accepted.dylib", preserve_from=approval))
    requirement = released["inserted"][0]["id"]
    accepted = checkpoint(graph, "Keep the public function result for all inputs")
    return function, abi, requirement, released["revision"], approval, accepted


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


def verify_restoration(binary, before, root):
    oracle, version = reference(root)
    graph = root / "paeth.spg.json"
    function, abi, requirement, revision, approval, accepted = setup(binary, graph, oracle)
    issue, reorder = mutations(graph, function)
    initial = json.loads(graph.read_bytes())["nodes"]
    fault = checked(binary, graph, "apply", dict(revision=revision, edits=[issue, reorder]))
    broken = graph.read_bytes()
    anchor = checkpoint(graph, "Save a missed tie plus a valid reordering of the sum")
    control = checked(binary, graph, "verify", {"summary": True})
    if control["failed"] or control["result_equivalence_summary"]["different"] != 1:
        raise ValueError(("fixtures must pass while the proof fails", control))
    checked(binary, graph, "build", dict(artifact="dylib", output="broken.dylib"))
    original = c_export(root / "accepted.dylib")
    faulty = c_export(root / "broken.dylib")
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
            or repaired["verified_result_equivalence"] != [requirement]
            or len(repaired["verified_requirements"]) != len(SAVED) * 2):
        raise ValueError(("unexpected recovery receipt", repaired))
    nodes = json.loads(graph.read_bytes())["nodes"]
    if nodes != dict(initial, **{str(reorder["id"]): reorder["node"]}) or nodes[str(abi)] != initial[str(abi)]:
        raise ValueError("the restoration did not preserve the independent edit or public ABI")
    report = checked(binary, graph, "deliver", dict(revision=repaired["revision"], edits=[],
                                                      artifact="dylib", output="repaired.dylib", preserve_from=accepted))
    if report["artifact"]["status"] != "published":
        raise ValueError(report)
    result = c_export(root / "repaired.dylib")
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
    return dict(libpng=version, prior_processor=previous, approved_commit=approval,
                restored_expression=repaired["restored_expression"], preserved_expression=reorder["id"],
                saved_inputs=len(SAVED), native_requirements=len(repaired["verified_requirements"]),
                external_observations=observed, faulty_mismatches=mismatches,
                exhaustive_inputs=256**3, exhaustive_faulty_mismatches=exhaustive_mismatches,
                recovery_seconds=round(elapsed, 6))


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


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--before", type=Path)
    args = parser.parse_args()
    binary = args.binary.resolve()
    before = args.before.resolve() if args.before else None
    with TemporaryDirectory(prefix="mizume-png-paeth-recovery-") as temp:
        root = Path(temp)
        report = verify_restoration(binary, before, root)
        report["rejected_ambiguity"] = reject_unsafe_choice(binary, root / "ambiguous", False)
        report["rejected_other_contract"] = reject_unsafe_choice(binary, root / "conflict", True)
    report["processor_sha256"] = sha256(binary.read_bytes()).hexdigest()
    if before:
        report["prior_processor_sha256"] = sha256(before.read_bytes()).hexdigest()
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
