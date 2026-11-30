"""Pinned input and importer preparation shared by the MBTA studies."""

from contextlib import contextmanager
import csv
from hashlib import file_digest, sha256
import os
from pathlib import Path
from shutil import copyfileobj, copytree, ignore_patterns
from stat import S_ISREG
from subprocess import PIPE, run
from tempfile import SpooledTemporaryFile
from zipfile import ZipFile


ARCHIVE_SHA256 = "0080c5e7b934984d11c077e80a7f9e4fd1e69fa26436de70ac9051b3897b94a8"


UNSUPPORTED = {
    "calendar_dates": ("holiday_name",),
    "feed_info": ("feed_id",),
    "levels": ("level_elevation",),
    "pathways": ("facility_id", "wheelchair_length", "wheelchair_traversal_time",
                 "pathway_name", "pathway_code", "instructions"),
    "routes": ("route_fare_class", "line_id", "listed_route", "network_id"),
    "stop_times": ("checkpoint_id", "continuous_pickup", "continuous_drop_off"),
    "stops": ("platform_name", "stop_address", "municipality", "on_street", "at_street", "vehicle_type"),
    "transfers": ("min_walk_time", "min_wheelchair_time", "suggested_buffer_time", "wheelchair_transfer"),
    "trips": ("trip_route_type", "route_pattern_id"),
}


class InvalidRecord(ValueError):
    def __init__(self, table, record):
        super().__init__(f"{table}: record {record} has a different field count")
        self.table = table
        self.record = record


def digest(path):
    with path.open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


def bounded_chunks(stream, limit, label):
    remaining = limit
    while True:
        read_size = 1024 * 1024 if remaining is None else min(1024 * 1024, remaining + 1)
        chunk = stream.read(read_size)
        if not chunk:
            return
        if remaining is not None:
            remaining -= len(chunk)
            if remaining < 0:
                raise ValueError(f"{label} exceeds its byte limit")
        yield chunk


def open_nonblocking(path, flags):
    return os.open(path, flags | os.O_NONBLOCK)


@contextmanager
def verified_snapshot(path, expected_sha256, *, max_bytes=None):
    if max_bytes is not None and max_bytes < 0:
        raise ValueError("the archive byte limit must be nonnegative")
    opener = None if max_bytes is None else open_nonblocking
    with open(path, "rb", buffering=0, opener=opener) as source, \
            SpooledTemporaryFile(max_size=8 * 1024 * 1024) as snapshot:
        if max_bytes is not None:
            info = os.fstat(source.fileno())
            if not S_ISREG(info.st_mode):
                raise ValueError("the archive input must be a regular file")
            if info.st_size > max_bytes:
                raise ValueError("archive exceeds its byte limit")
        checksum = sha256()
        for chunk in bounded_chunks(source, max_bytes, "archive"):
            checksum.update(chunk)
            snapshot.write(chunk)
        if checksum.hexdigest() != expected_sha256:
            raise ValueError("the archive does not match the approved SHA-256")
        snapshot.seek(0)
        yield snapshot


@contextmanager
def verified_archive(path, expected_sha256):
    with verified_snapshot(path, expected_sha256) as snapshot, ZipFile(snapshot) as feed:
        yield feed


def unpack(archive, target, expected_sha256=ARCHIVE_SHA256):
    target.mkdir()
    with verified_archive(archive, expected_sha256) as files:
        for name in files.namelist():
            path = Path(name)
            if path.name != name or path.suffix != ".txt":
                raise ValueError(f"unexpected member: {name!r}")
            with files.open(name) as source, (target / name).open("xb") as output:
                copyfileobj(source, output)


def normalize_csv(raw, target, *, calendar_checker=None):
    target.mkdir()
    for source in sorted(raw.glob("*.txt")):
        destination = target / source.name
        if source.stem == "calendar_dates" and calendar_checker is not None:
            with destination.open("xb") as output:
                result = run([calendar_checker, "--emit", "standard", source], stdout=output,
                             stderr=PIPE, text=True, timeout=30)
            if result.returncode or result.stderr:
                raise ValueError(f"{source.name}: {result.stderr.strip() or f'exit {result.returncode}'}")
            continue
        excluded = UNSUPPORTED.get(source.stem)
        if excluded is None:
            destination.symlink_to(source)
            continue
        with source.open(encoding="utf-8-sig", newline="") as data:
            records = csv.reader(data, strict=True)
            header = next(records)
            if len(header) != len(set(header)) or not set(excluded) <= set(header):
                raise ValueError(f"unexpected source schema for {source.name}")
            keep = [index for index, name in enumerate(header) if name not in excluded]
            columns = [header[index] for index in keep]
            lang = columns.index("feed_lang") if source.stem == "feed_info" else None
            with destination.open("x", encoding="utf-8", newline="") as stream:
                quoting = csv.QUOTE_ALL if source.stem == "trips" else csv.QUOTE_MINIMAL
                writer = csv.writer(stream, quoting=quoting)
                writer.writerow(columns)
                for number, row in enumerate(records, 2):
                    if len(row) != len(header):
                        raise InvalidRecord(source.stem, number)
                    values = [row[index] for index in keep]
                    if lang is not None and values[lang] == "EN":
                        values[lang] = "en"
                    writer.writerow(values)


def sort_shapes_in_aggregate(upstream, target, *, descending=False):
    copytree(upstream, target, ignore=ignore_patterns("node_modules", ".git"))
    (target / "node_modules").symlink_to(upstream / "node_modules", target_is_directory=True)
    source = target / "lib/shapes.js"
    text = source.read_text()
    order = "shape_pt_sequence DESC" if descending else "shape_pt_sequence"
    for expression in ("ST_Point(shape_pt_lon, shape_pt_lat)", "shape_dist_traveled"):
        original = f"array_agg({expression})"
        if text.count(original) != 1:
            raise ValueError("select the pinned upstream implementation")
        text = text.replace(original, f"array_agg({expression} ORDER BY {order})")
    source.write_text(text)


def import_feed(args, importer, feed, database, expected=None):
    command = [args.node, importer / "cli.js", "--require-dependencies", "--ignore-unsupported",
               "--lower-case-lang-codes", "--", database, *sorted(feed.glob("*.txt"))]
    result = run(command, capture_output=True, text=True, timeout=180)
    errors = [line for line in result.stderr.splitlines() if line.startswith("[Error:")]
    if result.returncode != int(expected is not None) or expected and not any(
        expected in line for line in errors
    ):
        raise ValueError((result.returncode, result.stderr[:1500], expected))
    return dict(status=result.returncode, diagnostic=errors[0] if errors else None)
