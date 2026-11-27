"""Compare per-function file guarantees with guarantees on a public module."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmarks.agents.api_call_compatibility import CONTEXT, seed
from benchmarks.files.histogram import expected
from benchmarks.files.histogram_file_paths import PROBE, native_probe
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.recovery.literal_repair_replay import call


def size(value):
    return len(json.dumps(value, separators=(",", ":")).encode())


def target_module(graph):
    return next((int(id), node) for id, node in graph["nodes"].items()
                if node["kind"] == "module" and node["name"] == "processing")


def add_wrapper(graph, module, old, valid):
    edit = GraphEdits(graph["revision"], graph["next_id"])
    params = [edit.node("parameter", name=label, ty="path") for label in ("source","destination")]
    args = [edit.read(params[ordinal]) for ordinal in ((0, 1) if valid else (1, 0))]
    call = edit.node("call", function=graph["entry"], args=args)
    new = edit.function("next_entry", params, call)
    updated = dict(old, functions=[*old["functions"], new], exports=[*old["exports"], new])
    edit.requests.append(dict(op="replace", id=module, node=updated))
    return new, params, edit.requests[1:]


def apply(binary, graph, edits):
    state = json.loads(graph.read_bytes())
    return call(binary, graph, "apply", dict(revision=state["revision"], edits=edits, verify=True))


def verify_wrapper(binary, graph, wrapper):
    state = json.loads(graph.read_bytes())
    entry = state["entry"]
    retarget = [dict(op="replace", id=int(id), node=dict(node, targets=[wrapper]))
                for id, node in state["nodes"].items()
                if node["kind"] == "requirement" and node["targets"] == [entry]]
    response, applied = apply(binary, graph, [*retarget, dict(op="set_entry", entry=wrapper)])
    assert not response["isError"] and len(applied["verified_requirements"]) == 9, applied
    return native_probe(binary, graph)


def compare(binary, root, count):
    template = root / "initial" / "project.spg.json"
    roles, good, unknown = seed(binary, template, count, "covered")
    assert len(good) == count and not unknown
    content = template.read_bytes()
    graph = json.loads(content)
    module, old = target_module(graph)
    requirements = {}
    base = dict(kind="requirement", retained=True,
                statement="Read only the input argument and write only the output argument")
    requirements["tracked_functions"] = dict(base, targets=list(roles), allowed_file_effects=[
        dict(effect=effect, parameter=params[argument])
        for params in roles.values() for argument, effect in enumerate(("read","write"))
    ])
    requirements["public_module"] = dict(base, targets=[module],
                                         allowed_file_effects=CONTEXT["allowed_file_effects"])
    output = {}
    for name, requirement in requirements.items():
        work = root / name
        work.mkdir()
        project = work / "project.spg.json"
        project.write_bytes(content)
        insert = dict(op="insert", node=requirement)
        reply, stored = apply(binary, project, [insert])
        assert not reply["isError"] and len(stored["verified_requirements"]) == 9, stored
        stored_id = stored["inserted"][0]["id"]
        saved = project.read_bytes()
        reply, verified = call(binary, project, "verify", dict(strict=True))
        assert not reply["isError"] and verified["structural"] == [stored_id], verified

        changed = json.loads(saved)
        new, params, fault = add_wrapper(changed, module, old, False)
        reply, failure = apply(binary, project, fault)
        blocked = reply["isError"]
        if name == "public_module":
            assert blocked and project.read_bytes() == saved, failure
            diagnostic, = failure["diagnostics"]
            assert diagnostic["code"] == "file_path_not_allowed" and diagnostic["node"] == stored_id
            assert diagnostic["file_effect"]["target"] == new
        else:
            assert not blocked and len(failure["verified_requirements"]) == 9, failure
            faulty = work / "fault" / project.name
            faulty.parent.mkdir()
            faulty.write_bytes(project.read_bytes())
            reply, set_entry = call(binary, faulty, "apply", dict(revision=failure["revision"],
                                    edits=[dict(op="set_entry", entry=new)]))
            assert not reply["isError"], set_entry
            defect = native_probe(binary, faulty)
            assert defect["exit"] == 0 and defect["input_hex"] != PROBE.hex()
            assert defect["output_hex"] == b"previous".hex()
            # A control can update its explicit requirements when adding the export.
            project.write_bytes(saved)
            maintained = dict(requirement, targets=[*requirement["targets"],new], allowed_file_effects=[
                *requirement["allowed_file_effects"],
                dict(effect="read", parameter=params[0]), dict(effect="write", parameter=params[1]),
            ])
            replace = [dict(op="set_requirement_retained", id=stored_id, retained=False),
                       dict(op="replace", id=stored_id, node=maintained)]
            response, result = apply(binary, project, [*fault, *replace])
            assert response["isError"] and project.read_bytes() == saved
            assert result["diagnostics"][0]["code"] == "file_path_not_allowed", result

        assert project.read_bytes() == saved
        new, _, safe = add_wrapper(changed, module, old, True)
        reply, accepted = apply(binary, project, safe)
        assert not reply["isError"] and len(accepted["verified_requirements"]) == 9, accepted
        proof = verify_wrapper(binary, project, new)
        output[name] = dict(registration_edit_bytes=size(insert), last_export_edits_bytes=size(safe),
            old_checks=len(stored["verified_requirements"]), guarded_without_policy_edit=blocked,
            accepted_export_native=proof)
        if name == "tracked_functions":
            output[name]["policy_maintenance_edits_bytes"] = size(replace)
            output[name]["missed_export_native"] = defect
    assert output["tracked_functions"]["accepted_export_native"] == output["public_module"]["accepted_export_native"]
    return dict(public_functions=count, binary_sha256=sha256(binary.read_bytes()).hexdigest(), modes=output)


def compare_publication(binary, root):
    initial = root / "initial" / "project.spg.json"
    roles, accepted, _ = seed(binary, initial, 200, "covered")
    assert len(accepted) == len(roles) == 200
    initial_graph = json.loads(initial.read_bytes())
    module, node = target_module(initial_graph)
    rule = dict(kind="requirement", retained=True, statement="Preserve input and output roles",
                targets=[module], allowed_file_effects=CONTEXT["allowed_file_effects"])
    reply, stored = apply(binary, initial, [dict(op="insert", node=rule)])
    assert not reply["isError"], stored
    approved = initial.read_bytes()
    snapshot = json.loads(approved)
    editions = {}
    ids = []
    for method in ("replace", "export_function"):
        work = root / method
        work.mkdir()
        project = work / initial.name
        project.write_bytes(approved)
        for valid in (False, True):
            new, _, edits = add_wrapper(snapshot, module, node, valid)
            if method == "export_function":
                edits[-1] = dict(op="export_function", module=module, function=new)
            response, receipt = apply(binary, project, edits)
            if valid:
                assert not response["isError"] and len(receipt["verified_requirements"]) == 9, receipt
            else:
                assert response["isError"] and project.read_bytes() == approved, receipt
                assert receipt["diagnostics"][0]["code"] == "file_path_not_allowed", receipt
        editions[method] = dict(edit_bytes=size(edits), verified_saved_examples=9)
        ids.append((new, project))
    assert ids[0][1].read_bytes() == ids[1][1].read_bytes()
    selected, project = ids[-1]
    observed = verify_wrapper(binary, project, selected)
    assert observed["input_hex"] == PROBE.hex() and observed["output_hex"] == expected(PROBE,"repair").hex()
    return dict(binary_sha256=sha256(binary.read_bytes()).hexdigest(), public_functions=len(roles),
                final_snapshot_sha256=sha256(ids[0][1].read_bytes()).hexdigest(), modes=editions,
                both_rejected_the_fault=True, accepted_native=observed)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--export-function", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-api-file-policy-") as temporary:
        binary, root = args.binary.resolve(), Path(temporary).resolve()
        result = compare_publication(binary, root) if args.export_function else compare(binary, root, 200)
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
