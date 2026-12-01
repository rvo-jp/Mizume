"""Check that the resource lifetime draft rejects invalid edits atomically."""

from argparse import ArgumentParser
import json
from pathlib import Path

from benchmarks.support import call


def rejection_controls(compiler, graph):
    stored = graph.read_bytes()
    snapshot = json.loads(stored)
    nodes = {int(id): node for id, node in snapshot["nodes"].items()}
    next_id = snapshot["next_id"]
    second, = (id for id, node in nodes.items()
               if node["kind"] == "with_c_resource" and node.get("release_acquire_source"))
    source = nodes[second]["acquire_scope"]
    holder = nodes[source]["resource"]
    batch = nodes[second]["resource"]
    first, = (id for id, node in nodes.items()
              if node["kind"] == "with_c_resource" and node.get("acquire_scope") == source and id != second)
    first_body = nodes[first]["body"]
    second_body = nodes[second]["body"]
    error_import, = (id for id, node in nodes.items() if node.get("symbol") == "mz_arrow_next_status")

    def insert(kind, **fields):
        return dict(op="insert", node=dict(kind=kind, **fields))

    def replace(id, **fields):
        return dict(op="replace", id=id, node=dict(nodes[id], **fields))

    no_archive = dict(nodes[batch])
    del no_archive["archive"]
    dependent = dict(nodes[batch], acquire_independent=False,
                     acquire="control_retain_arrow_source", release="control_drop_retaining_arrow_batch")

    cases = (
        ("borrow_after_source_release", "invalid_c_resource_scope", [
            insert("unsafe_c_call", **{"import": error_import, "scope": source, "args": []}),
            insert("discard", value=next_id),
            replace(second_body, statements=[next_id+1, *nodes[second_body]["statements"]]),
        ]),
        ("continues_after_early_release", "invalid_early_c_release", [
            insert("i32", value=0),
            insert("discard", value=next_id),
            replace(first_body, statements=[second,next_id+1]),
        ]),
        ("inside_repetition", "invalid_early_c_release", [
            insert("bool", value=False),
            insert("block", statements=[second]),
            insert("while", condition=next_id, body=next_id+1),
            replace(first_body, statements=[next_id+2]),
        ]),
        ("owner_returns_status", "invalid_early_c_release", [
            replace(holder, release_returns="i32"),
        ]),
        ("unverified_foreign_promise", "invalid_c_acquire_independence", [
            dict(op="replace", id=batch, node=no_archive),
        ]),
        ("no_independent_acquisition", "invalid_early_c_release", [
            replace(batch, acquire_independent=False),
        ]),
        ("retained_sibling", "dependent_c_resource_live", [
            dict(op="insert", node=dependent),
            replace(first, resource=next_id),
        ]),
    )
    observed = {}
    for label, expected, edits in cases:
        reply, evidence = call(compiler, graph, "apply",
                               dict(revision=snapshot["revision"], edits=edits))
        codes = [item["code"] for item in evidence.get("diagnostics", ())]
        assert reply.get("isError") and expected in codes, (label,codes,evidence)
        assert graph.read_bytes() == stored
        observed[label] = codes
    return observed


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=lambda value: Path(value).resolve())
    parser.add_argument("graph", type=lambda value: Path(value).resolve())
    args = parser.parse_args()
    print(json.dumps(rejection_controls(args.compiler, args.graph), indent=2))
