"""Extract one checked PNG from a pinned PMTiles representation over HTTPS."""

import argparse
from ctypes import CDLL, c_int32, c_size_t, c_void_p, create_string_buffer
from hashlib import sha256
from pathlib import Path
import re
from stat import S_ISREG
from struct import unpack_from
from subprocess import DEVNULL, SubprocessError, run
from tempfile import TemporaryDirectory
import zlib

from benchmarks.files.https_ranges import ApprovedObject, RangeError, RangeReader
from benchmarks.files.pmtiles_graph_directory.coordinates import INVALID
from benchmarks.files.pmtiles_graph_directory.directory import CAPACITY

from benchmarks.files.pmtiles_graph_directory.range_plan import (
    DIRECTORY_DEPTH_LIMIT, FIRST_WINDOW, MAX_DIRECTORIES, MAX_TILE_BYTES,
    ROOT_BEYOND_WINDOW, STATE_FIELDS, STATE_SIZE,
)
TRANSFER_LIMIT = FIRST_WINDOW + (MAX_DIRECTORIES - 1) * CAPACITY + MAX_TILE_BYTES


class TileSteps:
    def __init__(self, library, *, required_header=None):
        native = CDLL(str(library))
        if required_header is not None and not hasattr(native, required_header):
            raise RangeError("the library does not support the requested PMTiles profile")
        self.tile_index = native.tile_index
        self.tile_index.argtypes = [c_size_t, c_size_t, c_size_t]
        self.tile_index.restype = c_size_t
        self.start = native.pmtiles_plan_start
        self.start.argtypes = [c_void_p, c_size_t, c_size_t, c_size_t, c_size_t, c_void_p, c_size_t]
        self.start.restype = c_int32
        self.advance = native.pmtiles_plan_advance
        self.advance.argtypes = [c_void_p, c_size_t, c_void_p, c_size_t, c_size_t, c_size_t, c_void_p, c_size_t]
        self.advance.restype = c_int32


def inflate_directory(data, limit=CAPACITY):
    stream = zlib.decompressobj(wbits=31)
    decoded = stream.decompress(data, limit + 1)
    if len(decoded) > limit or not stream.eof or stream.unused_data or stream.unconsumed_tail:
        raise RangeError("directory gzip does not fit the supported profile")
    return decoded


def choose_tile(steps, reader, tile_id, *, first_window=FIRST_WINDOW, decoded_directory_limit=CAPACITY):
    offset_of_request = STATE_FIELDS.index("request_offset") * 8
    current = create_string_buffer(STATE_SIZE)
    next_plan = create_string_buffer(STATE_SIZE)
    first_width = min(reader.source.size, first_window)
    first = reader.read_at(0, first_width)
    status = steps.start(first, len(first), reader.source.size, tile_id, first_width, current, len(current))
    if status == ROOT_BEYOND_WINDOW:
        raise RangeError("root directory is outside the initial PMTiles window")
    if status != 1:
        raise RangeError("PMTiles header cannot describe a bounded root directory")
    offset, length = unpack_from("<QQ", current, offset_of_request)
    directory = first[offset:offset + length] if offset + length <= len(first) else reader.read_at(offset, length)
    while True:
        decoded = inflate_directory(directory, decoded_directory_limit)
        status = steps.advance(decoded, len(decoded), current, len(current), offset, len(directory),
                               next_plan, len(next_plan))
        if status == DIRECTORY_DEPTH_LIMIT:
            raise RangeError("PMTiles directory depth exceeds the supported profile")
        if status not in (0, 1):
            raise RangeError(f"directory refused the tile (status {status})")
        offset, length = unpack_from("<QQ", next_plan, offset_of_request)
        response = reader.read_at(offset, length)
        if status == 0:
            return response
        directory = response
        current, next_plan = next_plan, current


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
        digest = sha256(image).hexdigest()
        info = approved.lstat()
        if not S_ISREG(info.st_mode) or info.st_size != len(image):
            raise RangeError("PNG verifier did not preserve the selected bytes")
        with approved.open("rb") as checked:
            if sha256(checked.read(len(image) + 1)).hexdigest() != digest:
                raise RangeError("PNG verifier did not preserve the selected bytes")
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
