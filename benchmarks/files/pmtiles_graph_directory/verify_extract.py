"""Exercise the coordinate command on real inputs and late failures."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from shlex import quote
from struct import unpack_from
from subprocess import run
import sys
from tempfile import TemporaryDirectory

from benchmarks.files.pmtiles_graph_directory.coordinates import coordinate_at


def exercise(selector, png_export, pmtiles, terrain, boston, work):
    target = work / "selected.png"
    previous = b"previous tile"

    def invoke(archive, coordinates, *, select=selector, check=png_export, destination=target):
        return run(
            [sys.executable, "-m", "benchmarks.files.pmtiles_graph_directory.extract_png",
             "--selector", select, "--png-export", check, archive, destination, *coordinates],
            capture_output=True, timeout=15,
        )

    successes = {}
    for label, archive, coordinates in (
        ("root", boston, ("9", "154", "189")),
        ("leaf", terrain, ("9", "511", "0")),
    ):
        target.write_bytes(previous)
        official = run([pmtiles, "tile", archive, *coordinates], capture_output=True, check=True, timeout=10)
        reply = invoke(archive, coordinates)
        assert reply.returncode == 0 and target.read_bytes() == official.stdout, reply.stderr
        successes[label] = {"sha256": sha256(official.stdout).hexdigest(), "bytes": len(official.stdout)}

    intact = boston.read_bytes()
    offset, length = unpack_from("<QQ", intact, 8)
    tile_offset, tile_length = unpack_from("<QQ", intact, 56)
    damaged = {}
    for name, byte_offset in (("directory_crc", offset + length - 8),
                              ("png_crc", tile_offset + tile_length - 1)):
        variant = bytearray(intact)
        variant[byte_offset] ^= 1
        archive = work / f"{name}.pmtiles"
        archive.write_bytes(variant)
        damaged[name] = archive

    failing = {}
    for tool, code in ((selector, 41), (png_export, 42)):
        script = work / f"fail-after-{tool.name}"
        script.write_text(f'#!/bin/sh\n{quote(str(tool))} "$@" || exit $?\nexit {code}\n')
        script.chmod(0o700)
        failing[code] = script
    delayed = work / "delay-after-png-export"
    delayed.write_text(f'#!/bin/sh\n{quote(str(png_export))} "$@" || exit $?\nexec sleep 30\n')
    delayed.chmod(0o700)
    absent = tuple(map(str, (9, *coordinate_at(121843 - ((1 << 18) - 1) // 3, 1 << 9))))
    valid = ("9", "154", "189")
    target.write_bytes(previous)
    inode = target.stat().st_ino
    rejected = {}
    for name, code, archive, coordinates, overrides in (
        ("missing_tile", 67, boston, absent, {}),
        ("directory_crc", 65, damaged["directory_crc"], valid, {}),
        ("png_crc", 65, damaged["png_crc"], valid, {}),
        ("negative", 64, boston, ("-1", "0", "0"), {}),
        ("overflow", 64, boston, ("9", str(1 << 64), "0"), {}),
        ("outside_zoom", 64, boston, ("32", "0", "0"), {}),
        ("outside_extent", 64, boston, ("9", "512", "0"), {}),
        ("late_selection", 41, boston, valid, {"select": failing[41]}),
        ("late_verification", 42, boston, valid, {"check": failing[42]}),
        ("verification_timeout", 74, boston, valid, {"check": delayed}),
    ):
        reply = invoke(archive, coordinates, **overrides)
        assert reply.returncode == code, (name, reply)
        if name == "verification_timeout":
            assert b"timed out" in reply.stderr, reply.stderr
        assert target.read_bytes() == previous and target.stat().st_ino == inode, name
        rejected[name] = code

    local = work / "same.pmtiles"
    local.write_bytes(intact)
    alias = work / "same.png"
    alias.hardlink_to(local)
    symbolic = work / "linked.png"
    symbolic.symlink_to(target)
    for name, bad_target in (("same_path", local), ("same_inode", alias), ("symlink", symbolic)):
        reply = invoke(local, valid, destination=bad_target)
        assert reply.returncode == 64 and local.read_bytes() == intact, (name, reply)
        assert alias.samefile(local) and symbolic.is_symlink() and target.read_bytes() == previous
        rejected[name] = 64
    assert not any(path.is_dir() for path in work.iterdir())
    return {"official_tiles": successes, "rejected_and_preserved": rejected}


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    for name in ("selector", "png_export", "pmtiles", "terrain", "boston"):
        parser.add_argument(name, type=lambda path: Path(path).resolve())
    with TemporaryDirectory(prefix="mizume-pmtiles-extract-") as temporary:
        print(json.dumps(exercise(**vars(parser.parse_args()), work=Path(temporary)), indent=2))
