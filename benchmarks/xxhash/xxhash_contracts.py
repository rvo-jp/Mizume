"""Reopen a direct XXH32 project and exercise retained examples from the independent upstream client."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import tempfile

from benchmarks.migration.api_migration import ROOT, submit
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.migration.public_migration import wrap
from benchmarks.xxhash.xxhash_migration import LIB, UPSTREAM, core, link_original_client, read_client, sha
from benchmarks.native.upstream_abi import output

ORACLE = ROOT / "docs/measurements/xxhash-partial-747aa15.jsonl"
DIRECT = ROOT / "docs/measurements/xxhash-direct-df38d55.jsonl"
PROBES = ((0, 0, 0), (1, 3, 0x80000000), (4, 1, 1), (15, 3, 0xffffffff),
          (16, 0, 0), (17, 1, 0x80000000), (65, 3, 0xffffffff))


def fixture_bytes(length, offset):
    return [(131*i + i//251) % 256 for i in range(offset, offset+length)]


def word_edit(nodes):
    helper, = [node for node in nodes.values() if node.get("name") == "little_endian_word"]
    root = helper["result"]
    pending, owned = [root], set()
    while pending:
        node_id = pending.pop()
        node = nodes[str(node_id)]
        children = {"binary": ("left", "right"), "view_byte": ("view", "index"),
                    "read": (), "size": (), "i32": ()}[node["kind"]]
        pending.extend(node[k] for k in children)
        owned.add(node_id)
    data, offset = [next(i for i in sorted(owned) if nodes[str(i)] == {"kind":"read", "binding":binding})
                    for binding in helper["params"]]
    replacement = {"kind":"view_u32_le", "view":data, "index":offset, "on_short":0}
    removed = sorted(owned - {root, data, offset})
    return [{"op":"replace","id":root,"node":replacement}, *({"op":"remove","id":i} for i in removed)]


def reference_data():
    _, *rows = map(json.loads, ORACLE.read_bytes().splitlines())
    oracle = {(r["length"], r["offset"], r["seed"]): wrap(r["upstream"]) for r in rows}
    with DIRECT.open() as stream:
        registered = json.loads(stream.readline())["builds"]["migrated"]["graph_sha256"]
    return oracle, registered


def example_edits(graph, oracle):
    state = json.loads(graph.read_bytes())
    nodes = state["nodes"]
    exported, = [n["function"] for n in nodes.values() if n.get("symbol") == "XXH32"]
    round_fn, = [n for n in nodes.values() if n.get("kind") == "function" and n["name"] == "round"]
    product = nodes[str(round_fn["result"])]
    rotation = nodes[str(product["left"])]
    count = rotation["right"]
    if product.get("op") != "multiply" or rotation.get("op") != "rotate_left" or nodes[str(count)] != {"kind":"i32","value":13}:
        raise ValueError("could not identify the block round in the registered graph")
    edits = []
    for length, offset, seed in PROBES:
        fixture = fixture_bytes(length, offset)
        edits.append({"op":"insert", "node":{"kind":"requirement","retained":True,
                      "statement":f"Match the upstream hash for {length} bytes at offset {offset} with seed {seed}",
                      "targets":[exported], "inputs":[fixture,wrap(seed)],
                      "expected_result":oracle[length,offset,seed]}})
    return exported, count, edits


def replay(binary, checkout, word_read=False):
    if output("git", "rev-parse", "HEAD", cwd=checkout) != UPSTREAM or output("git", "status", "--porcelain", cwd=checkout):
        raise ValueError("expected the pinned clean xxHash checkout")
    oracle, registered = reference_data()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        core(root, binary, "migrated", direct=True)
        graph = root / "mix.spg.json"
        if sha(graph) != registered:
            raise ValueError("the public direct implementation changed")
        exported, count, edits = example_edits(graph, oracle)

        def apply(edits, verify):
            revision = json.loads(graph.read_bytes())["revision"]
            return call(binary, graph, "apply", {"revision":revision, "verify":verify, "edits":edits})

        def observed(expected_failures):
            before = graph.read_bytes()
            result, response = call(binary, graph, "verify", {})
            checks = response["function_checks"]
            for key, check in zip(PROBES, checks, strict=True):
                expected = oracle[key]
                if (check["expected"] != expected or check["function"] != exported or
                        check["execution"] != {"status":"exited", "code":0} or
                        check["passed"] != (check["actual"] == expected) or
                        check["passed"] != (key not in expected_failures)):
                    raise ValueError("unexpected native observation")
            if result["isError"] or before != graph.read_bytes():
                raise ValueError("verification changed the graph or failed to run")
            return checks

        def rotation_edit(value):
            return [{"op":"replace", "id":count, "node":{"kind":"i32","value":value}}]

        result, receipt = apply(edits, True)
        if result["isError"]:
            raise ValueError(receipt)
        protected = graph.read_bytes()
        upstream = root / "upstream"
        upstream.mkdir()
        library = upstream / LIB
        output("clang", "-std=c17", "-O2", "-dynamiclib", checkout / "xxhash.c",
               "-Wl,-install_name,@rpath/" + LIB, "-o", library)
        original_client = link_original_client(upstream, checkout, library)
        if {key: wrap(value) for key, value in read_client(original_client).items()} != oracle:
            raise ValueError("published values differ from the unchanged upstream client")

        def external(stage, checked):
            directory = root / stage
            directory.mkdir()
            client = Path(shutil.copy2(original_client, directory / "client"))
            if sha(client) != sha(original_client):
                raise ValueError("external consumer changed")
            submit(binary, graph, [{"op":"compile", "artifact":"dylib", "output":str(directory / LIB)}])
            values = read_client(client)
            different = {key for key, bits in values.items() if wrap(bits) != oracle[key]}
            if (any(wrap(values[key]) != c["actual"] for key,c in zip(PROBES, checked, strict=True))
                    or (different and stage != "fault") or any(k[0] < 16 for k in different)):
                raise ValueError("unexpected external client results")
            packed = b"".join(bits.to_bytes(4, "big") for bits in values.values())
            return {"inputs":len(values), "different_from_upstream":len(different),
                    "results_sha256":hashlib.sha256(packed).hexdigest(), "library_sha256":sha(directory / LIB)}

        good = observed(set())
        native = {"healthy":external("healthy", good)}
        failed = {k for k in PROBES if k[0] >= 16}
        result, rejection = apply(rotation_edit(14), True)
        rejected_ids = {d["node"] for d in rejection["diagnostics"] if d["code"] == "function_example_failed"}
        if (not result["isError"] or graph.read_bytes() != protected or
                rejected_ids != {c["requirement"] for k,c in zip(PROBES,good,strict=True) if k in failed}):
            raise ValueError("verification did not reject precisely the failing block examples")
        result, receipt = apply(rotation_edit(14), False)
        if result["isError"]:
            raise ValueError(receipt)
        bad = observed(failed)
        native["fault"] = external("fault", bad)
        result, receipt = apply(rotation_edit(13), True)
        if result["isError"]:
            raise ValueError(receipt)
        fixed = observed(set())
        native["restored"] = external("restored", fixed)
        original, restored = json.loads(protected), json.loads(graph.read_bytes())
        if original.pop("revision") + 2 != restored.pop("revision") or original != restored or good != fixed:
            raise ValueError("repair changed additional program state")
        optimization = {}
        if word_read:
            prior = json.loads(graph.read_bytes())
            edits = word_edit(prior["nodes"])
            result, receipt = apply(edits, True)
            if result["isError"]:
                raise ValueError(receipt)
            after = json.loads(graph.read_bytes())
            for edit in edits:
                node_id = str(edit["id"])
                if edit["op"] == "remove":
                    del prior["nodes"][node_id]
                else:
                    prior["nodes"][node_id] = edit["node"]
            prior["revision"] += 1
            if prior != after or observed(set()) != good:
                raise ValueError("word read migration changed another node or a saved observation")
            native["word_read"] = external("word_read", good)
            optimization = {"word_edits":len(edits), "optimized_sha256":sha(graph)}

        return {"binary_sha256":sha(binary), "source_sha256":registered, "oracle_sha256":sha(ORACLE),
                "probes":PROBES, "protected_requirements":[c["requirement"] for c in good],
                **optimization, "upstream_commit":UPSTREAM, "client_sha256":sha(original_client), "external":native,
                "rotation_node":count, "rejected_requirements":sorted(rejected_ids),
                "healthy":good, "fault":bad, "restored":fixed}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--xxhash", type=Path, required=True)
    parser.add_argument("--word-read", action="store_true", help="also migrate the accepted implementation with its retained examples")
    args = parser.parse_args()
    print(json.dumps(replay(args.binary.resolve(), args.xxhash.resolve(), args.word_read)))
