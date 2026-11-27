"""Check the required external result through an adapter reorganization."""

from hashlib import sha256
import json
import os
from unittest.mock import patch

from benchmarks.compatibility import zlib_count_workflow as zlib
from benchmarks.migration.api_migration import GraphEdits
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_format import library_name
from benchmarks.recovery.literal_repair_replay import call


def compare(binary, graph, publish, old, new, cases, boundary):
    root = graph.parent
    saved = graph.read_bytes()
    state = json.loads(saved)
    nodes = state["nodes"]

    def node(identifier):
        return nodes[str(identifier)]

    symbol, function_id = boundary["symbol"], boundary["function"]
    function = node(function_id)
    result_id = function["result"]
    result = node(result_id)
    imported = result["import"]
    module, = (int(identifier) for identifier, item in nodes.items()
               if item["kind"] == "module" and function_id in item["functions"])
    export, = (int(identifier) for identifier, item in nodes.items() if item == boundary)
    edits = GraphEdits(state["revision"], state["next_id"])
    archive = edits.node("native_archive", name="zlib", sha256=new["digest"])
    pin = {"dependency": archive}
    current = dict(node(imported), archive=pin)
    legacy = edits.node(**dict(current, symbol=old["symbol"]))
    helper_params = [edits.node(**node(parameter)) for parameter in function["params"]]
    helper_result = edits.node(**dict(result, args=[edits.read(parameter) for parameter in helper_params]))
    helper = edits.node("function", name="decode_adapter", params=helper_params,
                        body=edits.node("block", statements=[]), returns=function["returns"], result=helper_result)
    witness = "other_decode_counts"
    edits.node(**dict(boundary, symbol=witness, function=helper))
    local = edits.node("let", name="decoded", ty=function["returns"], value=result_id)
    read = edits.read(local)
    prologue = [
        *edits.requests[1:],
        dict(op="replace", id=imported, node=current),
        dict(op="replace", id=module, node=dict(node(module), functions=[*node(module)["functions"], helper],
                                                exports=[*node(module)["exports"], helper])),
        dict(op="replace", id=function_id, node=dict(function, result=read)),
    ]

    def candidate(callee):
        return [
            *prologue,
            dict(op="replace", id=function["body"], node=dict(kind="block", statements=[local])),
            dict(op="replace", id=result_id, node=callee),
        ]

    approved_call = dict(kind="call", function=helper, args=result["args"])
    obsolete_call = dict(result, **{"import":legacy})
    request = dict(revision=state["revision"], output=library_name("approved-result"), dry_run=True)
    output = graph.with_name(request["output"])

    def run(**kwargs):
        return call(binary, graph, "deliver", dict(request, **kwargs))

    reply, unchecked = run(edits=candidate(obsolete_call), artifact="dylib",
                           preserve_from=publish["preserve_from"], baseline_evidence=publish["baseline_evidence"])
    if (reply["isError"] or unchecked["artifact"]["status"] != "verified"
            or unchecked["preservation"]["baseline_evidence"]["used"] != len(cases)):
        raise ValueError("old observations alone should still approve the obsolete API", unchecked)

    include = root / "approved-result-include"
    include.mkdir()
    files = ["zlib.h", "zconf.h"]
    for name in files:
        (include / name).write_bytes((root / new["version"] / name).read_bytes())
    relative = [f"{include.name}/{name}" for name in files]
    git(root, "add", "--", *relative)
    git(root, "commit", "--quiet", "-m", "Approve the updated zlib result source")
    commit = git(root, "rev-parse", "HEAD").stdout.strip()
    rules = [dict(export=symbol, **{"import":new["symbol"]})]
    policy = root / "result-policy.json"
    policy.write_text(json.dumps(dict(
        format=1, artifact="dylib", preserve_from=publish["preserve_from"],
        baseline_evidence=publish["baseline_evidence"],
        native_headers=[dict(archive=archive, sha256=new["digest"], commit=commit,
                             header=relative[0], files=relative, return_from=rules)],
    )))
    # The unrelated export uses the new symbol regardless of which API this entry uses.
    # A local holding the new result is insufficient if a later statement reassigns it.
    write = GraphEdits(state["revision"], edits.next_id)
    reassigned = write.node("set", binding=local, value=write.node(
        **dict(obsolete_call, args=[write.read(parameter) for parameter in function["params"]])))
    assigned = [
        *candidate(approved_call), *write.requests[1:],
        dict(op="replace", id=function["body"], node=dict(kind="block", statements=[local, reassigned])),
    ]
    renamed = dict(op="replace", id=export, node=dict(boundary, symbol="renamed_decode_counts"))
    rejected = {}
    with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
        for name, batch, code in (
            ("obsolete", candidate(obsolete_call), "unproven_native_export_result"),
            ("reassigned", assigned, "unproven_native_export_result"),
            ("missing_export", [*candidate(approved_call), renamed], "missing_approved_c_export"),
        ):
            reply, failure = run(edits=batch)
            if (not reply["isError"] or failure["diagnostics"][0]["code"] != code
                    or graph.read_bytes() != saved or output.exists()):
                raise ValueError("publication must reject the unproven source before writing", failure)
            rejected[name] = failure["diagnostics"][0]["code"]
        reply, released = run(edits=candidate(approved_call), dry_run=False, export_library_evidence=True)
    expected = [dict(archive=archive, checked_import_symbols=2, checked_export_results=1)]
    if (reply["isError"] or released["artifact"]["status"] != "published"
            or released["native_headers"] != expected
            or released["baseline_evidence"]["library"]["sha256"] != sha256(output.read_bytes()).hexdigest()):
        raise ValueError("the approved reorganization should publish the checked bytes", released)
    observers = {name: zlib.grade_counts(output, cases, old["observations"], symbol=name)[name]
                 for name in (symbol, witness)}
    graph.write_bytes(saved)
    return dict(approval=expected[0], required_return=rules[0],
                prior_checks_on_obsolete=unchecked["preservation"]["baseline_evidence"]["used"],
                prior_checks_on_release=released["preservation"]["baseline_evidence"]["used"],
                rejected=rejected, independent_client=observers)
