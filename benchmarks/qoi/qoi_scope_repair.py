"""Reuse a committed forwarding rule to repair scoped calls to the old QOI API."""

import argparse
import json
from pathlib import Path
import tempfile
from time import monotonic

from benchmarks.migration.api_migration import ROOT, submit
from benchmarks.migration.migration_transport import rpc_request
from benchmarks.qoi.qoi_parameter_migration import (
    HEADER_LENGTH, QOI_COMMIT, checked_call, compare_image, install_typed_client,
    kind_of, make_graph, reference_headers, work_items,
)
from benchmarks.recovery.literal_repair_replay import call


def measure(binary, upstream, directory, callers):
    cases = work_items(callers,max(3,callers//4))
    expected = reference_headers(upstream,directory,cases)
    graph = directory / "qoi.spg.json"
    ids = make_graph(binary,graph,cases,expected)
    legacy = dict(op="pack_parameters",function=ids["legacy"],variant="header_field_with_spec",name="spec",
                  pack=dict(record=ids["record"],start=1),caller_modules=[],inherit_examples=True,
                  retain_delegation="Keep old callers by passing the selected fields")
    receipt = checked_call(binary,graph,"apply",dict(revision=1,verify=True,edits=[legacy]))
    installed, = receipt["refactorings"]
    if installed["updated_calls"] != 0:
        raise ValueError("the prepared typed API must leave existing callers on the old wrapper")
    install_typed_client(binary,graph,ids,installed["variant"])
    initial_image = directory / "before-policy.dylib"
    submit(binary,graph,[dict(op="compile",artifact="dylib",output=str(initial_image))])
    initial = compare_image(initial_image,cases,expected,typed=True)
    if initial["mismatched"] or initial["typed_mismatches"]:
        raise ValueError("the original QOI release must agree with the independent implementation")

    before = graph.read_bytes()
    snapshot = json.loads(before)
    members = snapshot["nodes"][str(ids["module"])]["functions"]
    exception = members[0]
    rule = dict(kind="requirement",statement="Use ImageSpec in the migrated module apart from the compatibility consumer",
                retained=True,targets=[ids["legacy"]],
                forbid_calls=dict(modules=[ids["module"]],except_callers=[exception]))
    save_rule = dict(op="insert",node=rule)
    repair = dict(op="enforce_call_scope",requirement=snapshot["next_id"])
    arguments = dict(revision=snapshot["revision"],verify=True,edits=[save_rule,repair])
    failed, refusal = call(binary,graph,"apply",dict(arguments,edits=[save_rule]))
    diagnostics = refusal["diagnostics"]
    if not failed["isError"] or diagnostics[0]["code"] != "forbidden_call" or graph.read_bytes() != before:
        raise ValueError("without the repair, the proposed policy must identify the stale calls")
    if diagnostics[0]["call_policy"]["failed_calls"] != callers-1:
        raise ValueError("the retained policy applies to the wrong caller set")

    started = monotonic()
    fixed = checked_call(binary,graph,"apply",arguments)
    seconds = monotonic() - started
    result, = fixed["refactorings"]
    if result["updated_calls"] != callers-1 or result["forwarding_requirements"] != [installed["requirement"]]:
        raise ValueError("the Kernel repaired an unauthorized scope or forwarding rule")
    after = json.loads(graph.read_bytes())["nodes"]
    exception_name = snapshot["nodes"][str(exception)]["name"]
    slots = list(zip(ids["fields"],range(1,5),strict=True))
    for name, (site,callee,args) in ids["callers"].items():
        current = after[str(site)]
        if kind_of(name) != "selected" or name == exception_name:
            if current != snapshot["nodes"][str(site)]:
                raise ValueError(f"repair changed outside caller {name}")
        else:
            position,record = current["args"]
            expected_fields = [dict(field=field,value=args[index]) for field,index in slots]
            if (current["function"] != installed["variant"] or position != args[0]
                    or after[str(record)]["fields"] != expected_fields):
                raise ValueError(f"repair changed the arguments of {name} to {callee}")
    final_image = directory / "after-repair.dylib"
    submit(binary,graph,[dict(op="compile",artifact="dylib",output=str(final_image))])
    checked = compare_image(final_image,cases,expected,typed=True)
    if checked != initial or checked["checks_per_entry"] != HEADER_LENGTH*len(cases):
        raise ValueError("the repaired program changed an observable QOI result")
    return dict(stale_calls=callers,legitimate_old_calls=1,repaired_calls=result["updated_calls"],
                untouched_callers=len(cases)-callers,edits=len(arguments["edits"]),
                mcp_request_bytes=len(rpc_request("apply",arguments)),apply_seconds=round(seconds,6),
                verified_requirements=len(fixed["verified_requirements"]),native=checked,
                qoi_commit=QOI_COMMIT)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository",type=Path)
    parser.add_argument("--binary",type=Path,default=ROOT / "target/release/mizume")
    parser.add_argument("--callers",type=int,default=200)
    args = parser.parse_args()
    if args.callers < 2:
        parser.error("need one repair and one retained exception")
    with tempfile.TemporaryDirectory(prefix="mizume-qoi-scope-repair-") as tmp:
        result = measure(args.binary.resolve(),args.repository.resolve(),Path(tmp).resolve(),args.callers)
    print(json.dumps(result,indent=2,sort_keys=True))


if __name__ == "__main__":
    main()
