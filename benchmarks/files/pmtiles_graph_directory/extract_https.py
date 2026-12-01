"""Extract one checked PNG from a pinned PMTiles representation over HTTPS."""

import argparse
from ctypes import CDLL, c_int32, c_size_t, c_void_p, create_string_buffer
from hashlib import sha256
from pathlib import Path
import re
from struct import unpack
from subprocess import DEVNULL, SubprocessError, run
from tempfile import TemporaryDirectory
import zlib

from benchmarks.files.https_ranges import ApprovedObject, RangeError, RangeReader
from benchmarks.files.pmtiles_graph_directory.coordinates import INVALID
from benchmarks.files.pmtiles_graph_directory.directory import CAPACITY

HEADER_BYTES = 127
FIRST_WINDOW = 16384
MAX_DIRECTORIES = 4
MAX_TILE_BYTES = 2 << 20
TRANSFER_LIMIT = FIRST_WINDOW + (MAX_DIRECTORIES - 1) * CAPACITY + MAX_TILE_BYTES


class TileSteps:
    def __init__(self, library):
        native = CDLL(str(library))
        self.tile_index = native.tile_index
        self.tile_index.argtypes = [c_size_t, c_size_t, c_size_t]
        self.tile_index.restype = c_size_t
        self.header = native.pmtiles_png_header
        self.header.argtypes = [c_void_p, c_size_t, c_void_p, c_size_t]
        self.header.restype = c_int32
        self.step = native.pmtiles_directory_step
        self.step.argtypes = [c_void_p, c_size_t, c_size_t, c_size_t, c_size_t, c_void_p, c_size_t]
        self.step.restype = c_int32


def inflate_directory(data):
    stream = zlib.decompressobj(wbits=31)
    decoded = stream.decompress(data, CAPACITY + 1)
    if len(decoded) > CAPACITY or not stream.eof or stream.unused_data or stream.unconsumed_tail:
        raise RangeError("directory gzip does not fit the supported profile")
    return decoded


def choose_tile(steps, reader, tile_id):
    first = reader.read_at(0, min(reader.source.size, FIRST_WINDOW))
    if len(first) < HEADER_BYTES:
        raise RangeError("short PMTiles header")
    fields = create_string_buffer(48)
    if steps.header(first, HEADER_BYTES, fields, len(fields)) != 0:
        raise RangeError("PMTiles header does not describe the supported PNG profile")
    root, root_length, leaf, leaf_length, tiles, tile_length = unpack("<6Q", fields.raw)
    for start, extent in ((root, root_length), (leaf, leaf_length), (tiles, tile_length)):
        if start + extent > reader.source.size:
            raise RangeError("PMTiles section exceeds the approved object extent")
    if not HEADER_BYTES <= root < root + root_length <= len(first):
        raise RangeError("root directory is outside the initial PMTiles window")

    directory = first[root:root + root_length]
    selection = create_string_buffer(16)
    for depth in range(MAX_DIRECTORIES):
        decoded = inflate_directory(directory)
        status = steps.step(decoded, len(decoded), tile_id, leaf_length, tile_length,
                            selection, len(selection))
        if status not in (0, 1):
            raise RangeError(f"directory refused the tile (status {status})")
        position, length = unpack("<2Q", selection.raw)
        if status == 0:
            if not 0 < length <= MAX_TILE_BYTES:
                raise RangeError("selected PNG exceeds its byte limit")
            return reader.read_at(tiles + position, length)
        if not 0 < length <= CAPACITY:
            raise RangeError("leaf directory exceeds its compressed size limit")
        if depth == MAX_DIRECTORIES - 1:
            raise RangeError("PMTiles directory depth exceeds the supported profile")
        directory = reader.read_at(leaf + position, length)


def extract(library, png_export, source, destination, coords, *, expected=None, seconds=15, curl="curl"):
    if destination.is_symlink() or (destination.exists() and not destination.is_file()):
        raise RangeError("destination must be a regular file or a new file")
    if expected is not None and not re.fullmatch("[0-9a-f]{64}", expected):
        raise RangeError("invalid expected PNG SHA-256")
    steps = TileSteps(library)
    if min(coords) < 0 or max(coords) > INVALID:
        raise RangeError("coordinates exceed the accepted integer range")
    tile_id = steps.tile_index(*coords)
    if tile_id == INVALID:
        raise RangeError("invalid tile coordinates")
    with TemporaryDirectory(dir=destination.parent, ignore_cleanup_errors=True) as name:
        work = Path(name)
        reader = RangeReader(source, work, limit=TRANSFER_LIMIT, seconds=seconds, curl=curl)
        image = choose_tile(steps, reader, tile_id)
        raw, approved = work / "raw.png", work / "approved.png"
        raw.write_bytes(image)
        run([png_export, raw, approved], stdin=DEVNULL, stdout=DEVNULL, timeout=10, check=True)
        digest = sha256(approved.read_bytes()).hexdigest()
        if expected is not None and digest != expected:
            raise RangeError("validated PNG differs from its expected SHA-256")
        approved.replace(destination)
    return dict(tile_id=tile_id, sha256=digest, windows=reader.windows,
                downloaded=sum(item["length"] for item in reader.windows))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("etag")
    parser.add_argument("size", type=int)
    parser.add_argument("destination", type=Path)
    parser.add_argument("coords", type=int, nargs=3, metavar="ZXY")
    parser.add_argument("--library", required=True, type=lambda path: Path(path).resolve())
    parser.add_argument("--png-export", required=True, type=lambda path: Path(path).resolve())
    parser.add_argument("--expected")
    arguments = vars(parser.parse_args())
    try:
        source = ApprovedObject(**{key: arguments.pop(key) for key in ("url", "etag", "size")})
        extract(source=source, **arguments)
    except (OSError, ValueError, zlib.error, SubprocessError) as error:
        parser.exit(65, f"{error}\n")


if __name__ == "__main__":
    main()
