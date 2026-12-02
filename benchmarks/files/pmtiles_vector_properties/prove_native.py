"""Independently grade one executable on real archives and failed output transactions."""
import argparse
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import resource
import signal
from subprocess import run
from tempfile import TemporaryDirectory

from pmtiles.reader import Reader

from benchmarks.files.pmtiles_vector_properties.compare import grade
from benchmarks.files.pmtiles_vector_properties.prove import raw_fixture, uleb, wrap
from benchmarks.files.pmtiles_vector_properties.real import BASEMAP, BASEMAP_TILE_SHA, ZCTA_SHA


BOSTON_RANGES = (
    (0, 16384, "base-start.bin", "e664f5e67a977780974813e76d1f9a7fbd1cf006a52993920327863735d1cfbd"),
    (139633802606, 124702, "osm-range-139633802606-124702.bin",
     "e58143c8f41bc062a772874b75893957948f11d47abb54f79147cafe2238a34e"),
    (8772734867, 99075, "osm-range-8772734867-99075.bin", BASEMAP_TILE_SHA),
)


def invoke(binary, source, target, coordinate, digest, layer, key, kind, **kwargs):
    return run([binary, source, target, *map(str, coordinate), digest, layer, key, kind],
               env={"PATH": ""}, capture_output=True, timeout=25, **kwargs)


def report(binary, archive, destination, coordinate, tile, layer, key, kind):
    digest = sha256(tile).hexdigest()
    result = invoke(binary, archive, destination, coordinate, digest, layer, key, kind)
    assert result.returncode == 0 and not result.stdout and not result.stderr, result
    return grade(gzip.decompress(tile), layer, key, destination)


def directory_reader(archive):
    def read(offset, length):
        archive.seek(offset)
        return archive.read(length)
    return Reader(read)


def fill_boston(destination, captures):
    with destination.open("xb") as output:
        output.truncate(BASEMAP.size)
        for start, width, name, digest in BOSTON_RANGES:
            data = (captures / name).read_bytes()
            assert len(data) == width and sha256(data).hexdigest() == digest, name
            output.seek(start)
            output.write(data)
    assert destination.stat().st_blocks * 512 <= 1 << 20


def reject(binary, target, source, compressed, expected_code=65, **options):
    original = target.read_bytes(), target.stat().st_ino
    result = invoke(binary, source, target, (0, 0, 0),
                    options.pop("digest", sha256(compressed).hexdigest()),
                    options.pop("layer", "north"), "value", options.pop("kind", "any"), **options)
    assert result.returncode == expected_code and not result.stdout, result
    assert (target.read_bytes(), target.stat().st_ino) == original
    return result.stderr.decode("utf-8", "replace")


def test_failures(binary, work):
    original = raw_fixture().SerializeToString()
    encoded = gzip.compress(original, mtime=0)
    source, output = work / "test.pmtiles", work / "unchanged.jsonl"
    source.write_bytes(wrap(encoded))
    output.write_text("old report\n")
    retained = {}

    def refuse(name, tile, **options):
        candidate = work / (name + ".pmtiles")
        candidate.write_bytes(wrap(tile))
        retained[name] = reject(binary, output, candidate, tile, **options)

    retained["wrong_approval"] = reject(binary, output, source, encoded, digest="0" * 64)
    retained["wrong_kind"] = reject(binary, output, source, encoded, kind="sint")
    retained["missing_layer"] = reject(binary, output, source, encoded, layer="unknown")
    broken = raw_fixture()
    broken.layers[0].features[-1].tags[-1] = 10000
    refuse("late_dictionary_index", gzip.compress(broken.SerializeToString(), mtime=0))
    broken = raw_fixture()
    broken.layers[0].values[0].uint_value = 3
    refuse("mixed_property_types", gzip.compress(broken.SerializeToString(), mtime=0))
    # Keep the encoded string's length but change one of its Unicode bytes.
    invalid_utf8 = original.replace("東京".encode(), b"\xff" + "東京".encode()[1:], 1)
    assert invalid_utf8 != original
    refuse("non_utf8_property", gzip.compress(invalid_utf8, mtime=0))
    bad_gzip = encoded[:-8] + bytes([encoded[-8] ^ 1]) + encoded[-7:]
    refuse("gzip_crc", bad_gzip)
    refuse("gzip_concat", encoded + encoded)
    refuse("expanded_limit", gzip.compress(bytes((2 << 20) + 1), mtime=0))
    # One shared dictionary value expands to over 4 MiB as JSON-escaped text.
    verbose = raw_fixture()
    verbose.layers[0].values[0].string_value = "\0" * (700 * 1024)
    limited = gzip.compress(verbose.SerializeToString(), mtime=0)
    refuse("report_capacity", limited)
    assert "invalid_mvt_properties" in retained["report_capacity"]
    incomplete = work / "incomplete.pmtiles"
    incomplete.write_bytes(wrap(encoded)[:-1])
    retained["short_archive"] = reject(binary, output, incomplete, encoded)
    outside = work / "outside-section.pmtiles"
    outside.write_bytes(wrap(encoded, directory=b"\x01\x00\x01" + uleb(len(encoded)) + b"\x02"))
    retained["outside_tile_section"] = reject(binary, output, outside, encoded)
    alias = work / "alias.jsonl"
    os.link(source, alias)
    retained["hardlink_alias"] = reject(binary, alias, source, encoded)
    assert source.read_bytes() == bytes(wrap(encoded))

    def output_limit():
        signal.signal(signal.SIGXFSZ, signal.SIG_DFL)
        resource.setrlimit(resource.RLIMIT_FSIZE, (7, 7))

    failure = reject(binary, output, source, encoded, expected_code=74, preexec_fn=output_limit)
    assert failure == "", failure
    retained["file_size_limit"] = failure

    for name, create in (
        ("output_symlink", lambda path: path.symlink_to(output.name)),
        ("output_fifo", os.mkfifo),
        ("output_directory", lambda path: path.mkdir()),
    ):
        destination = work / name
        create(destination)
        result = invoke(binary, source, destination, (0, 0, 0), sha256(encoded).hexdigest(),
                        "north", "value", "string")
        assert result.returncode == 65 and b"output_not_regular" in result.stderr, result
        retained[name] = result.stderr.decode()
    assert output.read_text() == "old report\n"
    assert not [p.name for p in work.iterdir() if ".mizume-output." in p.name]
    return retained


def check(args):
    args.work.mkdir()
    assert sha256(args.zcta.read_bytes()).hexdigest() == ZCTA_SHA
    data = {}
    with args.zcta.open("rb") as archive:
        reader = directory_reader(archive)
        for name, coordinate, key, kind in (
            ("boston_zcta", (7, 38, 48), "ZCTA5CE10", "string"),
            ("world_zcta", (0, 0, 0), "ALAND10", "int"),
        ):
            data[name] = report(args.binary, args.zcta, args.work / (name + ".jsonl"),
                                coordinate, reader.get(*coordinate), "zcta", key, kind)
    if args.basemap_capture:
        with TemporaryDirectory(dir=args.work) as scratch:
            archive = Path(scratch) / "capture.pmtiles"
            fill_boston(archive, args.basemap_capture)
            coordinate = (12, 1239, 1514)
            with archive.open("rb") as original:
                tile = directory_reader(original).get(*coordinate)
            assert sha256(tile).hexdigest() == BASEMAP_TILE_SHA
            for layer, key, kind in (
                ("pois", "elevation", "sint"), ("buildings", "height", "double"), ("roads", "is_tunnel", "bool"),
            ):
                name = f"boston_{layer}_{key}"
                data[name] = report(args.binary, archive, args.work / (name + ".jsonl"),
                                    coordinate, tile, layer, key, kind)
    # This also detects a stale 128 KiB selector limit without the optional capture.
    tile = gzip.compress(raw_fixture().SerializeToString(), mtime=0)
    entries = 33000
    def directory(entries):
        return (uleb(entries) + b"\0" + b"\1" * (entries - 1)
                + b"\1" * entries + uleb(len(tile)) * entries + b"\1" * entries)

    large = directory(entries)
    assert 128 * 1024 < len(large) < 512 * 1024
    archive = args.work / "large-directory.pmtiles"
    archive.write_bytes(wrap(tile, directory=large))
    expanded = report(args.binary, archive, args.work / "large-directory.jsonl",
                      (0, 0, 0), tile, "north", "value", "string")
    refused = test_failures(args.binary, args.work)
    above_limit = directory(105000)
    assert len(above_limit) > 512 * 1024
    archive = args.work / "oversized-directory.pmtiles"
    archive.write_bytes(wrap(tile, directory=above_limit))
    refused["directory_capacity"] = reject(binary=args.binary, target=args.work / "unchanged.jsonl",
                                            source=archive, compressed=tile)
    return {"executable_sha256": sha256(args.binary.read_bytes()).hexdigest(),
            "real": data, "expanded_directory": expanded | {"decoded_bytes": len(large)},
            "preservation_conditions": len(refused), "diagnostics": refused}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("binary", "zcta", "work"):
        parser.add_argument(name, type=lambda path: Path(path).resolve())
    parser.add_argument("--basemap-capture", type=lambda path: Path(path).resolve())
    print(json.dumps(check(parser.parse_args()), indent=2))
