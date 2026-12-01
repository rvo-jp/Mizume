"""Make one bounded, same-typed C argument migration through structural edits."""

import json
from subprocess import run

from benchmarks.support import GraphEdits

SYMBOL = "catalog_row_summary"
KNOWN_KINDS = {
    "parameter", "block", "function", "binary", "view_len", "view_byte", "let", "set",
    "for_range", "read", "i32", "size", "size_low_i32", "size_from_u32", "call",
    "requirement", "module", "c_export",
}
EXAMPLE_FIELDS = {"kind", "retained", "statement", "targets", "expected_result", "exit_code", "inputs"}


def fixed_baseline(graph, commit):
    if len(commit) != 40 or any(character not in "0123456789abcdef" for character in commit):
        raise ValueError("select the approved full Git commit")
    raw = run(["git", "show", f"{commit}:{graph.name}"], cwd=graph.parent,
              capture_output=True, check=True, timeout=10).stdout
    if raw != graph.read_bytes():
        raise ValueError("this migration starts only from the unchanged approved snapshot")
    model = json.loads(raw)
    if "tracked_ids" not in model:
        raise ValueError("track stable identities before approving the graph")
    return model, raw


def prepared_edits(model, symbol, desired, *, incorrect_wrapper=False):
    nodes = {int(key):value for key,value in model["nodes"].items()}
    if set(node["kind"] for node in nodes.values()) - KNOWN_KINDS:
        raise ValueError("the trial does not reason about these additional graph operations")

    def one(predicate, reason):
        lines = [(identifier,node) for identifier,node in nodes.items() if predicate(node)]
        if len(lines) != 1:
            raise ValueError(reason)
        return lines[0]

    export_id, export = one(lambda node:node.get("kind")=="c_export" and node.get("symbol")==symbol,
                            "choose a unique C export")
    function_id = export["function"]
    old = nodes[function_id]
    for node in nodes.values():
        if node["kind"] == "c_export" and node["function"] == function_id and node != export:
            raise ValueError("the trial requires one existing C entrance to the function")
        if node["kind"] == "requirement":
            if set(node) - EXAMPLE_FIELDS:
                raise ValueError("the trial only carries forward simple native examples")
            if function_id in node["targets"]:
                raise ValueError("the trial requires an explicit migration for direct SPG requirements")
    params = old["params"]
    if sorted(params) != sorted(desired) or params == desired:
        raise ValueError("select a nontrivial permutation of the same parameter identities")
    signature = export.get("signature")
    if (signature != {"params":["const_u8_bytes"]*len(params),"returns":"size"} or
        set(export) != {"kind","function","symbol","signature"} or old["returns"]!="size"):
        raise ValueError("this trial needs a direct readonly C byte-span export with an owned numeric result")
    if any(nodes[parameter]["ty"]!="byte_view" for parameter in params):
        raise ValueError("the function must retain its readonly byte-span arguments")

    module_id, module = one(lambda node:node.get("kind")=="module" and function_id in node["exports"],
                            "choose one module owning the published function")

    e = GraphEdits(model["revision"],model["next_id"])
    fork_name = symbol+"_in_approved_order"
    parameters = {identifier:e.node(**nodes[identifier]) for identifier in params}
    wrong_order = params if incorrect_wrapper else desired
    forwarded = e.node("call",function=function_id,args=[e.read(parameters[parameter]) for parameter in wrong_order])
    wrapper = e.node("function",name=fork_name,params=list(parameters.values()),returns="size",
                     body=e.node("block",statements=[]),result=forwarded)
    e.node(**dict(export,symbol=symbol+"_v2"))
    result = list(e.requests[1:])

    def replace(identifier, value):
        result.append(dict(op="replace",id=identifier,node=value))

    replace(function_id,dict(old,params=desired))
    replace(export_id,dict(export,function=wrapper))
    replace(module_id,dict(module,functions=[*module["functions"],wrapper],exports=[*module["exports"],wrapper]))
    internal = 0
    for identifier,node in nodes.items():
        if node.get("kind")=="call" and node["function"]==function_id:
            if any(nodes[argument]["kind"]!="read" for argument in node["args"]):
                raise ValueError("the trial only permutes already-evaluated readonly variables at internal calls")
            old_arguments = dict(zip(params,node["args"],strict=True))
            replace(identifier,dict(node,args=[old_arguments[parameter] for parameter in desired]))
            internal += 1
    return result,dict(wrapper=wrapper,export=export_id,implementation=function_id,internal_calls=internal)
