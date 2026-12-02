"""Grade the projected property and failed publication paths."""
import argparse
from ctypes import CDLL, c_int32, c_size_t, c_void_p, create_string_buffer
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys

from mapbox_vector_tile.Mapbox.vector_tile_pb2 import tile

from benchmarks.files.pmtiles_graph_directory.construction import fixture
from benchmarks.files.pmtiles_graph_directory.directory import CAPACITY, MVT_DECODED_CAPACITY
from benchmarks.files.pmtiles_vector_properties.compare import grade


def uleb(value):
    encoded = bytearray()
    while value >= 128:
        encoded.append(128 | (value & 127))
        value >>= 7
    return bytes(encoded + bytes([value]))


def field(number, data):
    return uleb(number << 3 | 2) + uleb(len(data)) + data


def wrap(encoded, *, vector=True, directory=None):
    prefix = bytes([1, 0, 1]) + uleb(len(encoded)) + b"\x01" if directory is None else directory
    archive = bytearray(fixture(prefix, encoded))
    if vector:
        archive[98:100] = b"\x02\x01"
    return archive


def raw_fixture():
    shape = tile()
    layer = shape.layers.add(name="north", version=2, extent=4096)
    layer.keys.append("value")
    layer.values.add(string_value="004\x00東京\u2028")
    layer.values.add(string_value="next")
    layer.features.add(id=0, type=1, geometry=[9, 0, 0], tags=[0, 0])
    layer.features.add(type=1, geometry=[9, 1, 2])
    layer.features.add(id=(1 << 64) - 1, type=1, geometry=[9, 1, 2], tags=[0, 1])
    other = shape.layers.add(name="south", version=2, extent=4096)
    other.keys.append("value")
    other.values.add(sint_value=-(1 << 63))
    other.values.add(uint_value=(1 << 64) - 1)
    other.values.add(bool_value=False)
    other.values.add(float_value=-0.0)
    other.values.add(double_value=float("inf"))
    for index in range(5):
        other.features.add(id=index, type=1, geometry=[9, 0, 0], tags=[0, index])
    return shape


def expected_profile(shape, feature_tags):
    first = shape.layers[0]
    feature = first.features[0].SerializeToString()
    old_tags = field(2, b"\x00\x00")
    assert old_tags in feature
    old_feature = field(2, feature)
    replacement = field(2, feature.replace(old_tags, feature_tags, 1))
    assert old_feature in first.SerializeToString()
    return field(3, first.SerializeToString().replace(old_feature, replacement, 1))


def check(args, archive, output, encoded, layer, attribute, *, kind=None, error=None,
          decoder=None, tile_sha256=None, library=None):
    command = [sys.executable, "-m", "benchmarks.files.pmtiles_vector_properties.project",
               "--archive", archive, "--library", library or args.library, "--decoder", decoder or args.decoder,
               "--output", output, "--coordinate", "0", "0", "0",
               "--layer", layer, "--attribute", attribute,
               "--tile-sha256", tile_sha256 or sha256(encoded).hexdigest()]
    if kind is not None:
        command.extend(["--kind", kind])
    result = subprocess.run(command, capture_output=True, text=True, timeout=20)
    if error is not None:
        if result.returncode != 65 or error not in result.stderr or result.stdout:
            raise ValueError(result)
        return None
    if result.returncode != 0 or result.stderr:
        raise ValueError(result)
    return json.loads(result.stdout)


def check_directory_profile(args, encoded, output):
    width = uleb(len(encoded))

    def directory(entries):
        ids = b"\x00" + b"\x01" * (entries - 1)
        unit = b"\x01" * entries
        return uleb(entries) + ids + unit + width * entries + unit

    good = directory(32_768)
    assert CAPACITY < len(good) <= MVT_DECODED_CAPACITY
    expanded = args.work / "expanded-index.pmtiles"
    expanded.write_bytes(wrap(encoded, directory=good))
    assert check(args, expanded, output, encoded, "north", "value")["rows"] == 3

    too_much = directory(MVT_DECODED_CAPACITY // (3 + len(width)) + 1)
    excessive = args.work / "too-much-index.pmtiles"
    excessive.write_bytes(wrap(encoded, directory=too_much))
    old = output.read_bytes(), output.stat().st_ino
    check(args, excessive, output, encoded, "north", "value", error="directory gzip does not fit")
    assert old == (output.read_bytes(), output.stat().st_ino)

    library = CDLL(str(args.library))
    select = library.pmtiles_directory_step
    select.argtypes = (c_void_p, c_size_t, c_size_t, c_size_t, c_size_t, c_void_p, c_size_t)
    select.restype = c_int32
    untouched = b"?" * 16
    port = create_string_buffer(untouched, len(untouched))
    assert select(good, len(good), 0, 0, len(encoded), port, len(port)) == 0
    port.raw = untouched
    assert select(too_much, len(too_much), 0, 0, len(encoded), port, len(port)) == 65
    assert port.raw == untouched
    return len(good)


def proof(args):
    args.work.mkdir()
    original = raw_fixture()
    raw = original.SerializeToString()
    encoded = gzip.compress(raw, mtime=0)
    source, output = args.work / "original.pmtiles", args.work / "properties.jsonl"
    source.write_bytes(wrap(encoded))
    expanded_directory = check_directory_profile(args, encoded, output)
    valid = {}
    for layer, attribute, kind in (("north", "value", "string"), ("south", "value", None),
                                   ("south", "unknown", None)):
        check(args, source, output, encoded, layer, attribute, kind=kind)
        valid[f"{layer}.{attribute}"] = grade(raw, layer, attribute, output)
    old = output.read_bytes(), output.stat().st_ino

    def refuse(name, data, reason, *, vector=True):
        candidate = args.work / (name + ".pmtiles")
        candidate.write_bytes(wrap(data, vector=vector))
        check(args, candidate, output, data, "north", "value", error=reason)

    late = raw_fixture()
    late.layers[0].features[-1].tags[-1] = 127
    refuse("late-out-of-range", gzip.compress(late.SerializeToString(), mtime=0), "decoder failed")

    duplicate = raw_fixture()
    duplicate.layers[0].keys.append("value")
    duplicate.layers[0].features[0].tags.extend([1, 0])
    refuse("duplicate-attribute", gzip.compress(duplicate.SerializeToString(), mtime=0), "occurs twice")

    duplicate_layer = raw_fixture()
    duplicate_layer.layers[1].name = "north"
    refuse("duplicate-layer", gzip.compress(duplicate_layer.SerializeToString(), mtime=0), "duplicate layer")

    ambiguous = raw_fixture()
    ambiguous.layers[0].values[0].int_value = 3
    refuse("several-value-fields", gzip.compress(ambiguous.SerializeToString(), mtime=0), "several fields")

    missing = raw_fixture()
    missing.layers[0].values[0].ClearField("string_value")
    refuse("no-value-field", gzip.compress(missing.SerializeToString(), mtime=0), "has no type")

    for field_name in ("version", "extent"):
        incomplete = raw_fixture()
        incomplete.layers[0].ClearField(field_name)
        refuse("no-" + field_name, gzip.compress(incomplete.SerializePartialToString(), mtime=0),
               "requires an explicit name, extent and version")

    for name, alternative in (
        ("valid-unpacked", b"\x10\x00\x10\x00"),
        ("valid-two-packed", field(2, b"\x00") + field(2, b"\x00")),
    ):
        outside = expected_profile(raw_fixture(), alternative)
        assert tile.FromString(outside).layers[0].features[0].tags == [0, 0]
        refuse(name, gzip.compress(outside, mtime=0), "one packed tags field")
    wide = expected_profile(raw_fixture(), field(2, uleb(1 << 32) + b"\x00"))
    refuse("oversized-index", gzip.compress(wide, mtime=0), "exceeds uint32")
    bad_crc = encoded[:-8] + bytes([encoded[-8] ^ 1]) + encoded[-7:]
    refuse("gzip-crc", bad_crc, "incorrect data check")
    refuse("extra-gzip-member", encoded + encoded, "one complete gzip member")
    refuse("expanded-limit", gzip.compress(bytes((2 << 20) + 1), mtime=0), "within 2 MiB")
    refuse("format-is-png", encoded, "header cannot describe", vector=False)

    check(args, source, output, encoded, "north", "value", kind="sint", error="expected sint")
    check(args, source, output, encoded, "missing", "value", error="requested layer is missing")
    check(args, source, output, encoded, "north", "value", tile_sha256="0" * 64, error="approval hash")
    if args.png_library:
        check(args, source, output, encoded, "north", "value", library=args.png_library,
              error="library does not support the requested PMTiles profile")
    failing_decoder = args.work / "late-decoder"
    failing_decoder.write_text("#!/bin/sh\nprintf 'complete-looking output\\n'\nexit 42\n")
    failing_decoder.chmod(0o700)
    check(args, source, output, encoded, "north", "value", decoder=failing_decoder, error="decoder failed (42)")
    alias = args.work / "alias.jsonl"
    os.link(source, alias)
    before = sha256(source.read_bytes()).hexdigest(), source.stat().st_ino
    check(args, source, alias, encoded, "north", "value", error="aliases a program input")
    assert before == (sha256(source.read_bytes()).hexdigest(), source.stat().st_ino)
    assert old == (output.read_bytes(), output.stat().st_ino)
    assert not list(args.work.glob(".pmtiles-vector-*"))
    return {"synthetic_projections": valid, "rejected_and_preserved": 20 + bool(args.png_library),
            "accepted_generated_directory_expanded_bytes": expanded_directory,
            "direct_native_directory_limit_checked": True}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("library", "decoder", "work"):
        parser.add_argument(name, type=lambda path: Path(path).resolve())
    parser.add_argument("--png-library", type=lambda path: Path(path).resolve())
    print(json.dumps(proof(parser.parse_args()), indent=2))
