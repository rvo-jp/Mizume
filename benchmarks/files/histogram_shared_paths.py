"""Repair one caller of a shared histogram implementation through its file policy."""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.files.file_cli import Case, case_passed, exercise
from benchmarks.files.histogram import FILENAMES, expected, workload
from benchmarks.files.histogram_file_paths import PROBE, fixture, native_probe
from benchmarks.recovery.literal_repair_replay import call


def apply(binary, graph, revision, edits, verify=False):
    return call(binary, graph, "apply", dict(revision=revision, edits=edits, verify=verify))


def seed(binary, graph):
    entry, _, _ = fixture(graph)
    state = json.loads(graph.read_bytes())
    nodes = state["nodes"]
    previous = nodes[str(entry)]
    module, = [int(id) for id, n in nodes.items() if n["kind"] == "module" and entry in n["functions"]]
    e = GraphEdits(state["revision"], state["next_id"])
    helper = e.node(**dict(previous, name="compute_histogram"))
    alternate_input = e.node("parameter", name="input", ty="path")
    alternate_output = e.node("parameter", name="output", ty="path")
    alternate = e.function("alternate", [alternate_input, alternate_output],
                          e.node("call", function=helper, args=[e.read(alternate_input), e.read(alternate_output)]))
    source = e.node("parameter", name="input", ty="path")
    output = e.node("parameter", name="output", ty="path")
    destination = e.node("let", name="destination", ty="path", value=e.read(output))
    raw = e.node("byte_buffer", name="probe", source=e.read(source))
    matches = e.binary("equal", e.node("byte_len", buffer=raw), e.integer(len(PROBE)))
    reassign = e.node("set", binding=destination, value=e.read(source))
    condition = e.node("if", condition=matches, then_block=e.node("block", statements=[reassign]),
                       else_block=e.node("block", statements=[]))
    argument = e.read(destination)
    forwarded = e.node("call", function=helper, args=[e.read(source), argument])
    body = e.node("block", statements=[destination, raw, condition])
    e.node("requirement", statement="The alternate caller keeps its own output argument",
           targets=[alternate], retained=True, allowed_file_effects=[
               dict(effect="read", parameter=alternate_input), dict(effect="write", parameter=alternate_output)])
    reply, receipt = apply(binary, graph, state["revision"], [
        *e.requests[1:],
        dict(op="replace", id=entry, node=dict(previous, params=[source, output], body=body, result=forwarded)),
        dict(op="replace", id=module, node=dict(nodes[str(module)], functions=[entry, helper, alternate])),
    ], verify=True)
    if reply["isError"] or len(receipt["verified_requirements"]) != 9:
        raise ValueError(receipt)
    observed = native_probe(binary, graph)
    if observed["exit"] != 0 or observed["input_hex"] != expected(PROBE, "change").hex():
        raise ValueError("the withheld input did not expose the wrong call argument")
    return dict(entry=entry, source=source, output=output, helper=helper, alternate=alternate,
                call=forwarded, argument=argument, before=observed)


def experiment(binary, baseline, directory):
    graph = directory / "shared" / "candidate.spg.json"
    roles = seed(binary, graph)
    old_bytes = graph.read_bytes()
    old = json.loads(old_bytes)
    policy = old["next_id"]
    node = dict(kind="requirement", statement="The histogram reads input and publishes only to output",
                targets=[roles["entry"]], retained=True, allowed_file_effects=[
                    dict(effect="read", parameter=roles["source"]), dict(effect="write", parameter=roles["output"])])
    edits = [dict(op="insert", node=node), dict(op="enforce_file_policy", requirement=policy)]
    rejected, before = apply(baseline, graph, old["revision"], edits, verify=True)
    if not rejected["isError"] or graph.read_bytes()!=old_bytes:
        raise ValueError("expected the direct-operation control to refuse the forwarded path")
    diagnostic, = before["diagnostics"]
    if (diagnostic["code"] != "file_path_not_allowed"
            or diagnostic["file_effect"]["witness"]["first_call"] != roles["call"]):
        raise ValueError(diagnostic)
    reply, receipt = apply(binary, graph, old["revision"], edits, verify=True)
    if reply["isError"] or len(receipt["verified_requirements"]) != 9:
        raise ValueError(receipt)
    route, = receipt["refactorings"]
    if route != dict(edit=1, requirement=policy, routed_call_arguments=1, routed_file_operations=0):
        raise ValueError(route)
    new = json.loads(graph.read_bytes())
    changed = [int(id) for id, n in old["nodes"].items() if new["nodes"].get(id) != n]
    if changed != [roles["argument"]] or new["nodes"][str(changed[0])] != dict(kind="read", binding=roles["output"]):
        raise ValueError("the edit changed more than the one caller argument")
    response, result = call(binary, graph, "build", {"output":"refit"})
    if response["isError"]:
        raise ValueError(result)
    probe = Case("wrong_shared_destination_for_nine_bytes", PROBE, "existing")
    fixtures = [*workload("change"), (probe, probe.outcome(expected(PROBE, "change")))]
    passed = []
    for i, (case, oracle) in enumerate(fixtures):
        root = directory / f"external-{i}"
        root.mkdir()
        observed, _ = exercise(graph.parent / "refit", root, case, oracle, FILENAMES)
        if not case_passed(observed):
            raise ValueError((case.name, observed))
        passed.append(case.name)
    return dict(binary_sha256=sha256(binary.read_bytes()).hexdigest(),
                baseline_sha256=sha256(baseline.read_bytes()).hexdigest(), roles=roles,
                baseline_diagnostic=diagnostic, receipt=receipt, changed=changed, passed=passed)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory() as work:
        print(json.dumps(experiment(args.binary.resolve(), args.baseline.resolve(), Path(work)), indent=2))


if __name__ == "__main__":
    main()
