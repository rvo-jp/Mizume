"""Verify the shipped XXH32 archive through stored examples and an independent C client."""
from argparse import ArgumentParser
import json
import os
from pathlib import Path
from platform import machine, system
from shlex import quote
from subprocess import check_output, run
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.compatibility.xxhash.xxhash_contracts import PROBES, fixture_bytes
from benchmarks.compatibility.xxhash.xxhash_migration import (
    UPSTREAM, consumer_source, direct_hash, mixing, read_client, sha,
)
from benchmarks.migration.public_migration import wrap
from benchmarks.support import GraphEdits, call


def compile_client(root, checkout, source, target, implementation):
    run(["clang", "-std=c17", "-O2", "-Werror", "-I", checkout, source, implementation, "-o", target],
        cwd=root, check=True, timeout=30, capture_output=True)
    return read_client(target)


def introduce_length_fault(graph, entry):
    snapshot = json.loads(graph.read_bytes())
    function = snapshot["nodes"][str(entry)]
    body = snapshot["nodes"][str(function["body"])]
    length, = [int(key) for key, node in snapshot["nodes"].items()
               if node.get("kind") == "let" and node.get("name") == "length"]
    edit = GraphEdits(snapshot["revision"], snapshot["next_id"])
    result = edit.node("let", name="release_value", ty="i32", value=function["result"])
    greater = edit.binary("size_less_than", edit.node("size", value=1), edit.read(length))
    smaller = edit.binary("size_less_than", edit.read(length), edit.node("size", value=3))
    condition = edit.binary("and", greater, smaller)
    changed = edit.binary("bit_xor", edit.read(result), edit.integer(1))
    assignment = edit.node("set", binding=result, value=changed)
    branch = edit.node("if", condition=condition,
                       then_block=edit.node("block", statements=[assignment]),
                       else_block=edit.node("block", statements=[]))
    output = edit.read(result)
    return [*edit.requests[1:],
            dict(op="replace", id=function["body"], node={**body, "statements": [*body["statements"], result, branch]}),
            dict(op="replace", id=entry, node={**function, "result": output})]


def initialize(binary, graph, reference):
    draft = GraphEdits()
    round_function, finish = mixing(draft, "migrated")
    direct_hash(draft, round_function, finish, True)
    export = draft.next_id - 1
    entry = draft.requests[-1]["node"]["function"]
    for length, offset, seed in PROBES:
        draft.node("requirement", statement=f"Upstream XXH32 on {length} bytes, offset {offset}, seed {seed}",
                   targets=[export], retained=True, inputs=[fixture_bytes(length, offset), wrap(seed)],
                   expected_result=wrap(reference[length, offset, seed]))
    draft.commit(binary, graph)
    return entry


def verify_release(binary, checkout):
    if (check_output(["git", "rev-parse", "HEAD"], cwd=checkout, text=True).strip() != UPSTREAM
            or check_output(["git", "status", "--porcelain"], cwd=checkout)):
        raise ValueError("expected the pinned clean xxHash checkout")
    with TemporaryDirectory(prefix="mizume-xxhash-archive-") as temp:
        root = Path(temp).resolve()
        source = root / "client.c"
        source.write_text(consumer_source())
        upstream_client = root / "reference"
        reference = compile_client(root, checkout, source, upstream_client, checkout / "xxhash.c")
        reference_file = root / "reference.txt"
        reference_file.write_bytes(check_output([upstream_client], timeout=10))
        probe = root / "approved.sh"
        probe.write_text(f'''#!/bin/sh
set -eu
clang -std=c17 -O2 -Werror -I {quote(str(checkout))} {quote(str(source))} "$1" -o ./client
./client > ./actual.txt
cmp -s ./actual.txt {quote(str(reference_file))}
''')
        probe.chmod(0o755)
        policy = root / "release.json"
        policy.write_text(json.dumps(dict(format=1, artifact="static_archive", native_probe=dict(
            executable=str(probe), sha256=sha(probe)))))
        graph = root / "mix.spg.json"
        entry = initialize(binary, graph, reference)
        original = graph.read_bytes()
        mutant = introduce_length_fault(graph, entry)
        archive = root / "public.a"

        def deliver(output, edits, **options):
            return call(binary, graph, "deliver", dict(
                revision=1, output=output, edits=edits, artifact="static_archive", **options))

        with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
            response, rejected = deliver(archive.name, mutant)
            assert response["isError"] and rejected["diagnostics"][0]["code"] == "release_probe_failed", rejected
            assert graph.read_bytes() == original and not archive.exists()
            response, preview = deliver(archive.name, [], dry_run=True)
            assert not response["isError"] and preview["artifact"]["status"] == "verified", preview
            assert not archive.exists()
            response, published = deliver(archive.name, [], expected_preflight_sha256=preview["preflight_sha256"])
            assert not response["isError"] and published["artifact"]["status"] == "published", published
        successful = compile_client(root, checkout, source, root / "compiled-candidate", archive)
        assert successful == reference and graph.read_bytes() == original
        assert sha(archive) == published["artifact"]["sha256"] == preview["artifact"]["sha256"]
        with patch.dict(os.environ):
            os.environ.pop("MIZUME_RELEASE_POLICY", None)
            response, ordinary = deliver("examples-only.a", mutant)
            assert not response["isError"] and ordinary["artifact"]["status"] == "published", ordinary
        altered = compile_client(root, checkout, source, root / "compiled-mutant", root / "examples-only.a")
        failures = [key for key in reference if reference[key] != altered[key]]
        assert len(failures) == 12 and {key[0] for key in failures} == {2}
        return dict(host=f"{system()} {machine()}", compiler=check_output(["clang", "--version"], text=True).splitlines()[0],
                    upstream=UPSTREAM, mizume_sha256=sha(binary), actual_archive_sha256=sha(archive),
                    artifact_bytes=archive.stat().st_size, independent_c_cases=len(reference),
                    checked_c_requirements=len(published["verified_requirements"]), without_probe_failures=len(failures),
                    wrong_length=[2], guarded_rejection=rejected["diagnostics"][0]["code"],
                    guarded_verified_status=preview["artifact"]["status"],
                    guarded_release_status=published["artifact"]["status"], same_saved_graph=True)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--xxhash", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(verify_release(args.binary.resolve(), args.xxhash.resolve()), indent=2))


if __name__ == "__main__":
    main()
