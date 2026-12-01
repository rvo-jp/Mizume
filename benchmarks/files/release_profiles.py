"""Publish regular and larger release comparison from one component."""

from argparse import ArgumentParser
from hashlib import file_digest
import json
from pathlib import Path
from shutil import copyfile

from benchmarks.files.components import publish_component
from benchmarks.support import ROOT, call, git


LARGE = {
    "release_compressed_limit": 32 << 20,
    "release_expanded_limit": 128 << 20,
    "release_member_limit": 32768,
    "release_index_slot_bytes": 4 << 20,
}
INDEX_ROWS_PER_MEMBER = {"archive_row_fields": 14, "ordered_rows": 2, "next_order": 2}


def query(binary, graph, tool, request):
    reply, evidence = call(binary, graph, tool, request)
    if reply["isError"]:
        raise ValueError(evidence)
    return evidence


def larger_profile(binary, graph):
    limits = query(binary, graph, "overview", {
        "names": list(LARGE), "include_nodes": True, "include_snapshot_sha256": True,
    })
    entry = limits["entry"]
    comparison = query(binary, graph, "overview", {"names": ["compare_archive_manifests"]})
    compare, = comparison["roots"]
    sources = query(binary, graph, "nodes", {
        "incoming_to": entry, "incoming_kind": "requirement",
        "incoming_context": True, "file_sizes_only": True,
        "subtrees": [dict(root=compare["id"], matching=dict(name=name))
                     for name in INDEX_ROWS_PER_MEMBER],
    })
    if (comparison["revision"] != limits["revision"] or sources["revision"] != limits["revision"]
            or sources["incoming"]["next_after"] is not None):
        raise ValueError("entry requirements changed during profile selection")
    rules = [src for src in sources["incoming"]["sources"] if src["node"].get("file_read_limits")]
    if len(rules) != 1 or sorted(row["max_bytes"] for row in rules[0]["node"]["file_read_limits"]) != (
        [65536, 65536, 8 << 20, 8 << 20]
    ):
        raise ValueError("the regular archive contract is missing")
    rule, = rules
    contract = rule["node"]
    for line in contract["file_read_limits"]:
        if line["max_bytes"] == 8 << 20:
            line["max_bytes"] = LARGE["release_compressed_limit"]

    declarations = {name: [] for name in LARGE}
    for root in limits["roots"]:
        declarations[root["name"]].append(limits["nodes"][str(root["id"])])
    edits = []
    for name, size in LARGE.items():
        (function,) = declarations[name]
        literal = function["result"]
        if function["params"] or limits["nodes"][str(literal)]["kind"] != "size":
            raise ValueError(f"{name} must return a size literal")
        edits.append(dict(op="replace", id=literal, node=dict(kind="size", value=size)))
    member_literal = declarations["release_member_limit"][0]["result"]
    regular_members = limits["nodes"][str(member_literal)]["value"]
    for page, (name, rows_per_member) in zip(sources["subtrees"], INDEX_ROWS_PER_MEMBER.items(), strict=True):
        array, = page["nodes"]
        node = array["node"]
        if (page["next_after"] is not None or node["kind"] != "array" or node["name"] != name
                or node["repeat"] != regular_members * rows_per_member):
            raise ValueError(f"unexpected regular index capacity: {name}")
        count = LARGE["release_member_limit"] * rows_per_member
        edits.append(dict(op="replace", id=array["id"], node={**node, "repeat": count}))
    edits.extend([
        dict(op="set_requirement_retained", id=rule["id"], retained=False),
        dict(op="replace", id=rule["id"], node=contract),
    ])
    return dict(revision=limits["revision"], snapshot_sha256=limits["snapshot_sha256"], edits=edits)


def build_profiles(binary, workspace):
    workspace.mkdir(mode=0o700)
    graph = workspace / "release.spg.json"
    component = ROOT / "apps/release-diff/diff.component.json"
    small = publish_component(binary, graph, component)
    regular_bytes = graph.read_bytes()
    git(workspace, "init", "--quiet")
    git(workspace, "add", graph.name)
    git(workspace, "commit", "--quiet", "-m", "Approve the regular comparison profile")
    approved = git(workspace, "rev-parse", "HEAD").stdout.strip()

    request = larger_profile(binary, graph)
    reply, rejected = call(binary, graph, "deliver", {
        **request, "output": "forbidden", "preserve_from": approved, "receipt": "summary",
    })
    codes = [item["code"] for item in rejected.get("diagnostics", [])]
    if (not reply["isError"] or "release_preservation_failed" not in codes
            or (workspace / "forbidden").exists() or graph.read_bytes() != regular_bytes):
        raise ValueError(f"the regular profile did not reject the larger policy: {rejected}")

    large_graph = workspace / "large.spg.json"
    copyfile(graph, large_graph)
    large = query(binary, large_graph, "deliver", {
        **request, "output": "release-diff-large", "receipt": "summary",
    })
    with (workspace / "release-diff-large").open("rb") as executable:
        if file_digest(executable, "sha256").hexdigest() != large["artifact"]["sha256"]:
            raise ValueError("the published larger executable differs from its receipt")
    return {
        "regular_sha256": small["artifact"]["sha256"],
        "regular_saved_checks": len(small["verified_requirements"]),
        "large_sha256": large["artifact"]["sha256"],
        "large_saved_checks": large["verified_requirements_count"],
        "regular_revision": small["revision"],
        "large_revision": large["revision"],
        "profile_edits": len(request["edits"]),
        "wrong_contract_rejected": codes,
    }


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("mizume", type=Path)
    parser.add_argument("workspace", type=Path, help="New directory for both verified executables.")
    args = parser.parse_args()
    print(json.dumps(build_profiles(args.mizume.resolve(), args.workspace.resolve()), indent=2))


if __name__ == "__main__":
    main()
