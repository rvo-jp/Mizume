"""Independently check the standalone PMTiles extractor and output lifecycle."""

from argparse import ArgumentParser
import gzip
from hashlib import file_digest
import json
import os
from pathlib import Path
import resource
import signal
import struct
from subprocess import run
from tempfile import TemporaryDirectory
import zlib


def word(value):
    result = bytearray()
    while value >= 128:
        result.append((value & 127) | 128)
        value >>= 7
    result.append(value)
    return result


def wrapped(tile, tile_id=0, zoom=0):
    directory = gzip.compress(b"\x01" + word(tile_id) + b"\x01" + word(len(tile)) + b"\x01", mtime=0)
    payload = 127 + len(directory)
    header = bytearray(127)
    header[:8] = b"PMTiles\x03"
    struct.pack_into("<8Q", header, 8, 127, len(directory), payload, 0, payload, 0, payload, len(tile))
    struct.pack_into("<3Q", header, 72, 1, 1, 1)
    header[96:102] = bytes([1, 2, 1, 2, zoom, zoom])
    return header + directory + tile


def chunk(kind, data):
    crc = zlib.crc32(kind + data)
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)


def image(size=None):
    signature = b"\x89PNG\r\n\x1a\n"
    header = chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
    pixels = chunk(b"IDAT", zlib.compress(b"\x00\x6a"))
    final = chunk(b"IEND", b"")
    if size is None:
        return signature + header + pixels + final
    n = size - len(signature + header + pixels + final) - 12
    return signature + header + chunk(b"tEXt", b"k\x00" + b"x" * (n - 2)) + pixels + final


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def compare(binary, working):
    source = working / "archive.pmtiles"
    output = working / "tile.png"
    reference = image()
    source.write_bytes(wrapped(reference))
    original = source.read_bytes()
    checks = {}

    def extract(destination, expected, detail=None, *, coords=("0", "0", "0"), preexec_fn=None):
        before = sorted(path.name for path in working.iterdir())
        result = run([binary, source, destination, *coords], capture_output=True, timeout=10, preexec_fn=preexec_fn)
        assert result.returncode == expected, result
        assert not result.stdout, result
        if detail is not None:
            assert json.loads(result.stderr) == {"error": detail}, result
        elif expected == 0:
            assert not result.stderr, result
        after = sorted(path.name for path in working.iterdir())
        made = [destination.name] if expected == 0 and destination.name not in before else []
        assert after == sorted(before + made), (before, after)
        return result.returncode

    extract(output, 0)
    assert output.read_bytes() == reference
    checks["valid_new_path"] = True
    output.write_bytes(b"old output")
    extract(output, 0)
    assert output.read_bytes() == reference
    checks["valid_replacement"] = True

    source_inode = source.stat().st_ino
    extract(source, 65, "output_input_alias")
    assert source.read_bytes() == original and source.stat().st_ino == source_inode
    checks["same_path"] = True
    hard_link = working / "hard-link"
    hard_link.hardlink_to(source)
    extract(hard_link, 65, "output_input_alias")
    assert source.read_bytes() == original and hard_link.stat().st_ino == source_inode
    checks["hard_link"] = True

    for name, setup in (
        ("input_symlink", lambda path: path.symlink_to(source)),
        ("unrelated_symlink", lambda path: path.symlink_to(output)),
        ("dangling_symlink", lambda path: path.symlink_to(working / "missing")),
        ("fifo", os.mkfifo),
        ("directory", Path.mkdir),
    ):
        destination = working / name
        setup(destination)
        before = destination.lstat()
        extract(destination, 65, "output_not_regular")
        assert destination.lstat().st_ino == before.st_ino and destination.lstat().st_mode == before.st_mode
        assert not (working / "missing").exists()
        assert source.read_bytes() == original and output.read_bytes() == reference
        checks[name] = True

    previous_inode = output.stat().st_ino
    extract(output, 64, coords=("32", "0", "0"))
    extract(output, 67, coords=("1", "0", "0"))
    assert output.read_bytes() == reference and output.stat().st_ino == previous_inode
    checks["invalid_coordinate_and_absent_tile"] = True

    fresh = working / "fresh.png"
    # The Hilbert curve ends at the upper-right grid index (x=max, y=0).
    largest_id = (4**32 - 1) // 3 - 1
    source.write_bytes(wrapped(reference, largest_id, 31))
    extract(fresh, 0, coords=("31", str(2**31 - 1), "0"))
    assert fresh.read_bytes() == reference
    fresh.unlink()
    checks["valid_at_largest_tile_id"] = True

    for name, payload in (
        ("late_crc", reference[:-1] + bytes([reference[-1] ^ 1])),
        ("trailing_after_iend", reference + b"x"),
        ("short_crc", reference[:-1]),
    ):
        source.write_bytes(wrapped(payload))
        extract(output, 65, "invalid_tile_png")
        extract(fresh, 65, "invalid_tile_png")
        assert output.read_bytes() == reference and output.stat().st_ino == previous_inode
        assert not fresh.exists()
        checks[name] = True

    outside = image(2 * 1024 * 1024 + 1)
    source.write_bytes(wrapped(outside))
    extract(output, 65)
    assert output.read_bytes() == reference and output.stat().st_ino == previous_inode
    checks["one_byte_above_tile_limit"] = True

    maximum = image(2 * 1024 * 1024)
    source.write_bytes(wrapped(maximum))
    extract(output, 0)
    assert output.read_bytes() == maximum
    checks["tile_at_limit"] = True

    def small_output_limit():
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (64, 64))

    previous_inode = output.stat().st_ino
    extract(output, 74, preexec_fn=small_output_limit)
    extract(fresh, 74, preexec_fn=small_output_limit)
    assert output.read_bytes() == maximum and output.stat().st_ino == previous_inode
    assert not fresh.exists()
    checks["failed_write_preserves_output"] = True
    return checks


def supplied_tiles(binary, working, samples):
    observed = {}
    for archive_name, zoom, column, row, expected in samples:
        source = Path(archive_name).resolve()
        output = working / "external-tile.png"
        result = run([binary, source, output, zoom, column, row], capture_output=True, timeout=10)
        assert result.returncode == 0 and not result.stdout and not result.stderr, result
        assert digest(output) == expected, source
        observed[source.name] = dict(coordinates=[int(zoom), int(column), int(row)],
                                     bytes=output.stat().st_size, sha256=expected)
        output.unlink()
    return observed


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=lambda path: Path(path).resolve())
    parser.add_argument("--sample", action="append", nargs=5, default=[],
                        metavar=("ARCHIVE", "Z", "X", "Y", "TILE_SHA256"))
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-pmtiles-tile-") as work:
        directory = Path(work)
        print(json.dumps(dict(
            executable_sha256=digest(args.binary),
            independent_checks=compare(args.binary, directory),
            samples=supplied_tiles(args.binary, directory, args.sample),
        ), indent=2))


if __name__ == "__main__":
    main()
