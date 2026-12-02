"""Inspect a named property in an approved gzip MVT tile and publish JSON Lines."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
from subprocess import DEVNULL, SubprocessError, run
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import zlib

from benchmarks.files.https_ranges import ApprovedObject, RangeError, RangeReader
from benchmarks.files.pmtiles_graph_directory.coordinates import INVALID
from benchmarks.files.pmtiles_graph_directory.directory import MVT_DECODED_CAPACITY
from benchmarks.files.pmtiles_graph_directory.extract_https import TRANSFER_LIMIT, TileSteps, choose_tile
from benchmarks.files.pmtiles_graph_directory.range_plan import HEADER_BYTES


TILE_LIMIT = 2 << 20
REPORT_LIMIT = 4 << 20
KINDS = ("string", "int", "sint", "uint", "float", "double", "bool")


class LocalReader:
    def __init__(self, descriptor):
        self.descriptor = descriptor
        self.start = os.fstat(descriptor)
        if not stat.S_ISREG(self.start.st_mode):
            raise RangeError("the archive must be a seekable regular file")
        self.source = SimpleNamespace(size=self.start.st_size)
        self.windows = []
        self.remaining = TRANSFER_LIMIT

    def read_at(self, offset, length):
        if not 0 <= offset < offset + length <= self.source.size or length > self.remaining:
            raise RangeError("range exceeds the approved file or read budget")
        data = os.pread(self.descriptor, length, offset)
        if len(data) != length:
            raise RangeError("incomplete PMTiles range")
        self.remaining -= length
        self.windows.append({"offset": offset, "length": length, "sha256": sha256(data).hexdigest()})
        return data

    def verify_stable(self):
        after = os.fstat(self.descriptor)
        if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (
                self.start.st_size, self.start.st_mtime_ns, self.start.st_ctime_ns):
            raise RangeError("the archive changed during selection")
        return self.start.st_dev, self.start.st_ino


def check_destination(path, forbidden):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISREG(info.st_mode):
        raise RangeError("the destination must be a regular file or a new name")
    if (info.st_dev, info.st_ino) in forbidden:
        raise RangeError("the destination aliases a program input")


def decode_tile(encoded):
    stream = zlib.decompressobj(wbits=31)
    decoded = stream.decompress(encoded, TILE_LIMIT + 1)
    if len(decoded) > TILE_LIMIT or not stream.eof or stream.unused_data or stream.unconsumed_tail:
        raise RangeError("the tile is not one complete gzip member within 2 MiB")
    return decoded


def choose_local(steps, source, tile_id):
    descriptor = os.open(source, os.O_RDONLY | os.O_NONBLOCK)
    try:
        reader = LocalReader(descriptor)
        encoded = choose_tile(steps, reader, tile_id, first_window=HEADER_BYTES,
                              decoded_directory_limit=MVT_DECODED_CAPACITY)
        identity = reader.verify_stable()
    finally:
        os.close(descriptor)
    return reader.windows, encoded, identity


def report_for(decoder, raw, layer, attribute, expected_kind):
    result = run([decoder, raw, layer, attribute], stdin=DEVNULL, capture_output=True, timeout=12)
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip()
        raise RangeError(f"attribute decoder failed ({result.returncode}): {detail}")
    if len(result.stdout) > REPORT_LIMIT:
        raise RangeError("attribute decoder output exceeds 4 MiB")
    rows = result.stdout.decode("utf-8").split("\n")
    if rows.pop() != "":
        raise RangeError("attribute decoder did not terminate its last row")
    for index, line in enumerate(rows):
        observed = json.loads(line)
        if observed["index"] != index:
            raise RangeError("attribute decoder did not preserve feature order")
        value = observed["property"]
        if expected_kind is not None and value is not None and value["kind"] != expected_kind:
            raise RangeError(f"feature {index} has kind {value['kind']}, expected {expected_kind}")
    return result.stdout, len(rows)


def project(args):
    if not re.fullmatch(r"[0-9a-f]{64}", args.tile_sha256):
        raise RangeError("select a lowercase SHA-256 for the approved compressed tile")
    if not all(0 < len(key.encode("utf-8")) <= 128 for key in (args.layer, args.attribute)):
        raise RangeError("layer and attribute names must be between 1 and 128 UTF-8 bytes")
    if min(args.coordinate) < 0 or max(args.coordinate) > INVALID:
        raise RangeError("coordinates exceed the valid unsigned range")
    steps = TileSteps(args.library, required_header="pmtiles_mvt_gzip_header")
    tile_id = steps.tile_index(*args.coordinate)
    if tile_id == INVALID:
        raise RangeError("invalid tile coordinates")

    forbidden = {(value.st_dev, value.st_ino) for value in (args.library.stat(), args.decoder.stat())}
    if args.archive is not None:
        initial = args.archive.stat()
        forbidden.add((initial.st_dev, initial.st_ino))
    check_destination(args.output, forbidden)
    with TemporaryDirectory(dir=args.output.parent, prefix=".pmtiles-vector-") as location:
        directory = Path(location)
        if args.archive is not None:
            windows, encoded, identity = choose_local(steps, args.archive, tile_id)
            forbidden.add(identity)
        else:
            if args.etag is None or args.size is None:
                raise RangeError("remote mode requires an approved ETag and object size")
            source = ApprovedObject(args.url, args.etag, args.size)
            reader = RangeReader(source, directory, limit=TRANSFER_LIMIT, seconds=20, curl=args.curl)
            encoded = choose_tile(steps, reader, tile_id, decoded_directory_limit=MVT_DECODED_CAPACITY)
            windows = reader.windows
        if sha256(encoded).hexdigest() != args.tile_sha256:
            raise RangeError("the selected tile does not match its approval hash")
        decoded = decode_tile(encoded)
        raw = directory / "selected.mvt"
        raw.write_bytes(decoded)
        output, rows = report_for(args.decoder, raw, args.layer, args.attribute, args.kind)
        checked = directory / "verified.jsonl"
        with checked.open("xb") as staged:
            staged.write(output)
            staged.flush()
            os.fsync(staged.fileno())
        check_destination(args.output, forbidden)
        checked.replace(args.output)
    return {"rows": rows, "report_sha256": sha256(output).hexdigest(), "expanded_bytes": len(decoded),
            "tile_id": tile_id, "ranges": windows, "read_bytes": sum(item["length"] for item in windows)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sources = parser.add_mutually_exclusive_group(required=True)
    sources.add_argument("--archive", type=Path)
    sources.add_argument("--url")
    parser.add_argument("--etag")
    parser.add_argument("--size", type=int)
    parser.add_argument("--curl", default="curl")
    parser.add_argument("--coordinate", nargs=3, required=True, type=int, metavar=("Z", "X", "Y"))
    for field in ("library", "decoder"):
        parser.add_argument(f"--{field}", required=True, type=lambda path: Path(path).resolve())
    parser.add_argument("--output", required=True, type=Path)
    for field in ("tile-sha256", "layer", "attribute"):
        parser.add_argument(f"--{field}", required=True)
    parser.add_argument("--kind", choices=KINDS)
    try:
        result = project(parser.parse_args())
    except (KeyError, TypeError, ValueError, OSError, SubprocessError, zlib.error) as error:
        parser.exit(65, f"pmtiles-vector-properties: {error}\n")
    print(json.dumps(result, separators=(",", ":")))


if __name__ == "__main__":
    main()
