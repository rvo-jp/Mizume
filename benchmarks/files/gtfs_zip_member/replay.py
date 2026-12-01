"""Deliver a bounded ZIP comparison variant of the checked-in GTFS CLI."""

from argparse import ArgumentParser
from hashlib import file_digest
from io import BytesIO
import json
import os
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

from benchmarks.files.components import publish_component
from benchmarks.support import ROOT, call


COMPONENT = ROOT / "apps/gtfs-stop-times/stop-times.component.json"
MEMBER = "stop_times.txt"
COMPARE = ["--mode", "compare"]
SIZE = 1 << 20
EXPECTED = {"matched": 2760170, "changed": 0, "left_only": 478, "right_only": 3484}
MBTA_SHA256 = (
    "0080c5e7b934984d11c077e80a7f9e4fd1e69fa26436de70ac9051b3897b94a8",
    "6274c0d95514c32972b075b1c1123821a40df19d6c74f132f4ff90af9ca53820",
)


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def raw(value):
    return value.encode("utf-8") if isinstance(value, str) else bytes(value)


def archive(value, name=MEMBER, *, compression=ZIP_DEFLATED):
    encoded = BytesIO()
    data = raw(value)
    with ZipFile(encoded, "w") as output:
        entry = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
        output.writestr(entry, data, compress_type=compression if data else ZIP_STORED)
    return encoded.getvalue()


def replacement(identifier, node):
    return {"op": "replace", "id": int(identifier), "node": node}


def candidate(graph, pin, *, archive_cap=32 * SIZE, packed_cap=64 * SIZE, expanded_cap=256 * SIZE):
    nodes = graph["nodes"]
    archive_id = graph["next_id"]
    edits = [{"op": "insert", "node": {"kind": "native_archive", "name": "libzip v1.12.1", "sha256": pin}}]
    (pair_id, pair), = ((key, value) for key, value in nodes.items() if value["kind"] == "fold_line_pair")
    options = dict(archive=archive_id, name=MEMBER, max_archive_bytes=archive_cap,
                   max_packed_read_bytes=packed_cap, max_expanded_bytes=expanded_cap)
    for side in ("left", "right"):
        pair[side].pop("stdin_max_bytes")
        pair[side]["zip_member"] = options.copy()
    edits.append(replacement(pair_id, pair))

    for identifier, node in nodes.items():
        if node["kind"] != "requirement" or node.get("argv", [])[:2] != COMPARE:
            continue
        files = node["files"]
        if node["argv"][2] == "-":
            node["argv"][2] = "before"
            content = node["streams"].pop("stdin")
            for label in ("setup", "expect"):
                files[label]["before"] = content
            node["statement"] = "Compare two members when one table has only its header."
        for label in ("setup", "expect"):
            files[label] = {path: list(archive(content)) for path, content in files[label].items()}
        edits.append({"op": "set_requirement_retained", "id": int(identifier), "retained": False})
        edits.append(replacement(identifier, node))
    return edits


def deliver(compiler, destination, pin, **limits):
    destination.mkdir()
    graph = destination / "program.spg.json"
    baseline = publish_component(compiler, graph, COMPONENT)
    before = json.loads(graph.read_bytes())
    baseline_verified = baseline["verified_requirements"]
    request = dict(revision=before["revision"], output="gtfs-stop-times-zip",
                   edits=candidate(before, pin, **limits))
    reply, receipt = call(compiler, graph, "deliver", request)
    assert not reply["isError"] and receipt["artifact"]["status"] == "published", receipt
    assert receipt["zip_line_decoder"] == {"abi": 1, "archive_sha256": pin}, receipt
    assert receipt["verified_requirements"] == baseline_verified
    binary = destination / "gtfs-stop-times-zip"
    assert digest(binary) == receipt["artifact"]["sha256"]
    return binary, graph, receipt


def invoke(binary, left, right):
    return run([binary, *COMPARE, left, right], capture_output=True, check=False, timeout=45)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("archives", type=Path)
    parser.add_argument("pin")
    parser.add_argument("inputs", type=Path, nargs="*")
    args = parser.parse_args()
    assert len(args.inputs) in (0, 2)
    if args.inputs:
        assert tuple(map(digest, args.inputs)) == MBTA_SHA256
    assert digest(args.archives / (args.pin + ".a")) == args.pin
    with TemporaryDirectory(prefix="mizume-gtfs-zip-") as work:
        with patch.dict(os.environ, {
            "MIZUME_NATIVE_ARCHIVES": str(args.archives.resolve()),
            "MIZUME_APPROVED_ZIP_LINE_ARCHIVE": args.pin,
        }):
            binary, graph, receipt = deliver(args.compiler, Path(work) / "application", args.pin)
        evidence = dict(graph_sha256=digest(graph), binary_sha256=digest(binary),
                        decoder=receipt["zip_line_decoder"],
                        verified_requirements=len(receipt["verified_requirements"]))
        if args.inputs:
            result = invoke(binary, *args.inputs)
            assert result.returncode == 0 and not result.stderr, result
            assert json.loads(result.stdout) == EXPECTED, result.stdout
            evidence["real_archives"] = dict(
                inputs=[dict(bytes=path.stat().st_size, sha256=digest(path)) for path in args.inputs],
                counts=json.loads(result.stdout),
            )
        print(json.dumps(evidence, indent=2))


if __name__ == "__main__":
    main()
