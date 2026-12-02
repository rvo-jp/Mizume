"""Verify selected real PMTiles properties using independent PMTiles and MVT readers."""
import argparse
import gzip
from hashlib import file_digest, sha256
import json
from pathlib import Path
import subprocess
import sys

from pmtiles.reader import Reader

from benchmarks.files.https_ranges import ApprovedObject, RangeReader
from benchmarks.files.pmtiles_vector_properties.compare import grade


ZCTA_SHA = "a23e4ab05fa7cfa6fc6902c256e94051ed436e85fb3e1682f8ad09ebc9ee82cd"
BASEMAP = ApprovedObject(
    "https://build.protomaps.com/20261201.pmtiles", '"11a359f29ed5fb9358116b2814bc81dc-522"', 139_983_903_117,
)
BASEMAP_TILE_SHA = "a458d2c5e4b6ef1733fbd9cc51651958a7d6f7d3af3472b315432046a672884f"


def observed(args, name, source_args, coordinate, layer, key, kind, reference):
    content = reference
    output = args.work / (name + ".jsonl")
    command = [
        sys.executable, "-m", "benchmarks.files.pmtiles_vector_properties.project",
        *source_args, "--library", args.library, "--decoder", args.decoder, "--output", output,
        "--coordinate", *map(str, coordinate), "--layer", layer, "--attribute", key, "--kind", kind,
        "--tile-sha256", sha256(content).hexdigest(),
    ]
    result = subprocess.run(command, capture_output=True, check=True, timeout=35)
    if result.stderr:
        raise ValueError(result.stderr)
    receipt = json.loads(result.stdout)
    score = grade(gzip.decompress(content), layer, key, output)
    assert receipt["rows"] == score["rows"] and receipt["report_sha256"] == score["report_sha256"]
    return {
        "coordinate": coordinate, "layer": layer, "attribute": key, "tile_sha256": sha256(content).hexdigest(),
        "compressed_tile_bytes": len(content), "extraction": receipt, "independent_score": score,
    }


def check(args):
    args.work.mkdir()
    results = {}
    with args.zcta.open("rb") as archive:
        if file_digest(archive, "sha256").hexdigest() != ZCTA_SHA:
            raise ValueError("the local ZCTA archive identity changed")

        def read(offset, length):
            archive.seek(offset)
            return archive.read(length)

        reader = Reader(read)
        for name, coordinate, key, kind, digest in (
            ("boston_zcta", (7, 38, 48), "ZCTA5CE10", "string",
             "c90cb1467c6ae6298a90c87f7fede591f986b7d9fc607e740651f8c379056734"),
            ("world_zcta", (0, 0, 0), "ALAND10", "int",
             "9a80b6e130360370e81d5df2379e98fae76a2d603d36f340bcfda5151df0153c"),
        ):
            tile = reader.get(*coordinate)
            if not tile or sha256(tile).hexdigest() != digest:
                raise ValueError(f"cannot reproduce the approved tile for {name}")
            results[name] = observed(args, name, ["--archive", args.zcta], coordinate, "zcta", key, kind, tile)

    if args.basemap:
        source = RangeReader(BASEMAP, args.work, limit=1 << 20, seconds=20)
        coordinate = (12, 1239, 1514)
        tile = Reader(source.read_at).get(*coordinate)
        if not tile or sha256(tile).hexdigest() != BASEMAP_TILE_SHA:
            raise ValueError("cannot reproduce the approved Boston basemap tile")
        (args.work / "range-body").unlink()
        for layer, key, kind in (
            ("pois", "elevation", "sint"), ("buildings", "height", "double"), ("roads", "is_tunnel", "bool"),
        ):
            name = f"boston_{layer}_{key}"
            results[name] = observed(
                args, name, ["--url", BASEMAP.url, "--etag", BASEMAP.etag, "--size", str(BASEMAP.size)],
                coordinate, layer, key, kind, tile,
            )
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("library", "decoder", "zcta", "work"):
        parser.add_argument(name, type=lambda path: Path(path).resolve())
    parser.add_argument("--basemap", action="store_true")
    print(json.dumps(check(parser.parse_args()), indent=2))
