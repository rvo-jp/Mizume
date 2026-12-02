"""Link exported Mizume range selection into a C++ caller on fixed Boston data."""
import argparse
import gzip
from hashlib import sha256
import json
from pathlib import Path
import struct
from subprocess import run

from pmtiles.tile import deserialize_directory, zxy_to_tileid

from benchmarks.files.pmtiles_graph_directory.range_exports import publish
from benchmarks.files.pmtiles_vector_properties.compare import grade
from benchmarks.files.pmtiles_vector_properties.prove_native import BOSTON_RANGES
from benchmarks.support import call


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def receipt(compiler, graph, tool, options):
    response, data = call(compiler, graph, tool, options)
    assert not response["isError"], data
    return data


def check(compiler, archive, captures, work):
    shared = publish(compiler, work, vector=True)
    graph = work / "ranges.spg.json"
    overview = receipt(compiler, graph, "overview", {"include_snapshot_sha256": True})
    snapshot = {key: overview[key] for key in ("revision", "snapshot_sha256")}
    outputs = (("c_header", "ranges.h"), ("object", "ranges.o"))
    for kind, name in outputs:
        receipt(compiler, graph, "build", snapshot | {"artifact": kind, "output": name})
    package = receipt(compiler, graph, "deliver", snapshot | {
        "edits": [], "artifact": "static_archive", "output": "ranges.a",
    })
    assert len(package["verified_requirements"]) == shared["verified"] == 15
    assert digest(work / "ranges.a") == package["artifact"]["sha256"]

    raw = []
    for _, extent, name, approval in BOSTON_RANGES:
        data = (captures / name).read_bytes()
        assert len(data) == extent and sha256(data).hexdigest() == approval
        raw.append(data)
    header, directory, tile = raw[0], gzip.decompress(raw[1]), gzip.decompress(raw[2])
    leaf_extent, tile_start, tile_extent = struct.unpack_from("<3Q", header, 48)
    tile_id = zxy_to_tileid(12, 1239, 1514)
    expected, = [entry for entry in deserialize_directory(raw[1])
                 if entry.tile_id <= tile_id < entry.tile_id + entry.run_length]
    assert expected.offset + tile_start == BOSTON_RANGES[2][0]
    assert expected.length == len(raw[2])
    prefix = f"{tile_id}\t{expected.offset}\t{expected.length}".encode()

    prepared = work / "directory.bin", work / "tile.mvt"
    for path, data in zip(prepared, (directory, tile), strict=True):
        path.write_bytes(data)
    path = Path(__file__).parent
    evidence = {}
    for artifact in ("ranges.o", "ranges.a"):
        executable = work / (artifact + "-client")
        run(["clang++", "-std=c++20", "-O2", "-Wall", "-Wextra", "-Werror",
             "-I", work, "-I", path, path / "embedded.cpp", work / artifact, archive,
             "-o", executable], check=True, timeout=30)
        result = run([executable, *prepared, str(leaf_extent), str(tile_extent), "pois", "elevation"],
                     env={"PATH": ""}, check=True, capture_output=True, timeout=25)
        observed, separator, contents = result.stdout.partition(b"\n")
        assert observed == prefix and separator and not result.stderr, result
        report = work / (artifact + ".jsonl")
        report.write_bytes(contents)
        evidence[artifact] = {"artifact_sha256": digest(work / artifact),
                              "client_sha256": digest(executable),
                              "report": grade(tile, "pois", "elevation", report)}
    assert evidence["ranges.o"]["report"] == evidence["ranges.a"]["report"]
    return {"snapshot": snapshot, "header_sha256": digest(work / "ranges.h"),
            "static_archive_retained_examples": len(package["verified_requirements"]),
            "archive_sha256": digest(archive), "tile_id": tile_id,
            "selected_absolute_range": [expected.offset + tile_start, expected.length],
            "artifacts": evidence}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("compiler", "archive", "captures", "work"):
        parser.add_argument(name, type=lambda path: Path(path).resolve())
    args = parser.parse_args()
    print(json.dumps(check(**vars(args)), indent=2))
