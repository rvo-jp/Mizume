"""Require the native verifier to accept an imported database before replacing it."""

import argparse
import csv
from datetime import date
from decimal import Decimal, InvalidOperation
from itertools import groupby
import json
from pathlib import Path
import re
from shutil import copyfile
from struct import pack
from subprocess import run
from tempfile import TemporaryDirectory

from .mbta_import import InvalidRecord, digest, import_feed, normalize_csv, sort_shapes_in_aggregate, unpack


DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def coordinate(text, bound):
    if text is None or not DECIMAL.fullmatch(text):
        raise ValueError(f"invalid coordinate: {text!r}")
    try:
        value = Decimal(text)
    except InvalidOperation as error:
        raise ValueError(f"invalid coordinate: {text!r}") from error
    if not -bound <= value <= bound:
        raise ValueError(f"coordinate exceeds ±{bound}: {text!r}")
    return float(value)


def source_observations(feed, output):
    source = feed / "shapes.txt"
    points = []
    with source.open(encoding="utf-8-sig", newline="") as file:
        for row in csv.DictReader(file, strict=True):
            shape, ordinal = row["shape_id"], row["shape_pt_sequence"]
            if (not shape or any(char in shape for char in "\t\r\n")
                    or not ordinal or not re.fullmatch(r"[0-9]+", ordinal)):
                raise ValueError(f"invalid shape point: {shape!r}, sequence {ordinal!r}")
            points.append((shape, int(ordinal), coordinate(row["shape_pt_lon"], 180),
                           coordinate(row["shape_pt_lat"], 90)))
    points.sort()
    with output.open("x", encoding="utf-8", newline="\n") as file:
        for shape, group in groupby(points, key=lambda row: row[0]):
            previous = -1
            for position, (_, order, lon, lat) in enumerate(group, 1):
                if order <= previous:
                    raise ValueError(f"invalid shape point: {shape!r}, sequence {order}")
                previous = order
                file.write(f"shape\t{shape}\t{position}\t{pack('>dd', lon, lat).hex()}\n")
        calendar = []
        with (feed / "calendar_dates.txt").open(encoding="utf-8-sig", newline="") as source:
            for row in csv.DictReader(source, strict=True):
                service, raw_date, kind = (row[key] for key in ("service_id", "date", "exception_type"))
                if (not service or any(char in service for char in "\t\r\n")
                        or not raw_date or not re.fullmatch(r"[0-9]{8}", raw_date) or kind not in {"1", "2"}):
                    raise ValueError(f"invalid calendar exception: {row!r}")
                normalized = date(int(raw_date[:4]), int(raw_date[4:6]), int(raw_date[6:]))
                calendar.append((service, normalized.isoformat(), kind))
        for service, day, kind in sorted(calendar):
            file.write(f"calendar\t{service}\t{day}\t{kind}\n")
    return len(points), len(calendar)


def publish(args, importer, raw, expected, destination, expected_count, expected_error=None):
    with TemporaryDirectory(prefix="pending-", dir=destination.parent) as directory:
        stage = Path(directory)
        feed = stage / "feed"
        normalize_csv(raw, feed)
        database = stage / "candidate.duckdb"
        imported = import_feed(args, importer, feed, database, expected_error)
        if imported["status"] != 0:
            return {"status": "import_failed", "import": imported}
        result = check_candidate(args, importer, database, expected, destination, expected_count)
        return {"import": imported, **result}


def check_candidate(args, importer, database, expected, destination, expected_count):
    if database.with_name(database.name + ".wal").exists():
        raise ValueError("the candidate still has a DuckDB write-ahead log")
    actual = database.parent / "observed.tsv"
    extract = Path(__file__).with_name("database_values.cjs")
    with actual.open("xb") as output:
        run([args.node, extract, importer, database], stdout=output, timeout=180, check=True)
    result = run([args.verifier, expected, actual], capture_output=True, timeout=30)
    if result.returncode not in (0, 1) or result.stderr:
        raise ValueError(f"the native verifier failed: {result.returncode} {result.stderr!r}")
    comparison = json.loads(result.stdout)
    status = "data_mismatch"
    if result.returncode == 0:
        complete = {"matched": expected_count, "changed": 0, "left_only": 0,
                    "right_only": 0, "first_difference": None}
        if comparison != complete:
            raise ValueError(f"the verifier did not report a complete match: {comparison!r}")
        if destination.is_symlink() or destination.with_name(destination.name + ".wal").exists():
            raise ValueError("the destination is a symbolic link or still has a DuckDB write-ahead log")
        database.replace(destination)
        status = "published"
    return {"status": status, "comparison": comparison}


def altered_feed(raw, target, table):
    target.mkdir()
    for source in raw.glob("*.txt"):
        destination = target / source.name
        if source.stem == table:
            copyfile(source, destination)
        else:
            destination.symlink_to(source)
    return target / f"{table}.txt"


def append_short_stop_time(raw, target):
    path = altered_feed(raw, target, "stop_times")
    with path.open("ab") as source:
        source.write(b"short,row\n")
    return target


def repeat_calendar_date(raw, target):
    path = altered_feed(raw, target, "calendar_dates")
    with path.open("rb") as source:
        source.readline()
        duplicate = source.readline()
    with path.open("ab") as source:
        source.write(duplicate)
    return target


def exercise(args, directory):
    raw = directory / "raw"
    unpack(args.archive, raw)
    expected = directory / "source-points.tsv"
    points, exceptions = source_observations(raw, expected)
    comparisons = points + exceptions

    forward = directory / "forward"
    reverse = directory / "reverse"
    sort_shapes_in_aggregate(args.importer, forward)
    sort_shapes_in_aggregate(args.importer, reverse, descending=True)
    database = directory / "published.duckdb"
    good = publish(args, forward, raw, expected, database, comparisons)
    if good["status"] != "published" or good["comparison"]["matched"] != comparisons:
        raise ValueError(f"an ordered candidate was not published: {good!r}")
    previous = digest(database)
    wrong = publish(args, reverse, raw, expected, database, comparisons)
    differences = wrong.get("comparison", {})
    if (wrong["status"] != "data_mismatch"
            or differences["matched"] + differences["changed"] != comparisons
            or differences["left_only"] or differences["right_only"]
            or digest(database) != previous):
        raise ValueError("a database with reversed points changed the published database")

    calendar_control = directory / "wrong-calendar"
    calendar_control.mkdir()
    candidate = calendar_control / "candidate.duckdb"
    copyfile(database, candidate)
    mutate = Path(__file__).with_name("flip_calendar_exception.cjs")
    run([args.node, mutate, forward, candidate], timeout=30, check=True)
    changed = check_candidate(args, forward, candidate, expected, database, comparisons)
    if (changed["status"] != "data_mismatch"
            or changed["comparison"] != {"matched": comparisons - 1, "changed": 1,
                                         "first_difference": points + 1, "left_only": 0, "right_only": 0}
            or digest(database) != previous):
        raise ValueError("changing an exception without changing the counts replaced the published database")

    # Decimal validity stays separate from the observed binary64 storage value.
    boundary_controls = {
        "90.0000000000000001": 90,
        "-180.0000000000000001": 180,
    }
    for value, bound in boundary_controls.items():
        if abs(float(value)) != bound:
            raise ValueError("the decimal control did not round to the bound")
        try:
            coordinate(value, bound)
        except ValueError:
            continue
        raise ValueError("an out-of-range decimal survived the source check")

    malformed = append_short_stop_time(raw, directory / "malformed")
    try:
        publish(args, forward, malformed, expected, database, comparisons)
    except InvalidRecord as error:
        late = {"table": error.table, "record": error.record}
    else:
        raise ValueError("a malformed record was accepted")
    if late != {"table": "stop_times", "record": 2760650} or digest(database) != previous:
        raise ValueError("late input did not preserve the published database")

    duplicated = repeat_calendar_date(raw, directory / "duplicate")
    duplicate = publish(args, forward, duplicated, expected, database, comparisons, "duplicate key")
    if duplicate["status"] != "import_failed" or digest(database) != previous:
        raise ValueError("a failed import changed the published database")
    return {
        "verifier_sha256": digest(args.verifier),
        "source_points": points,
        "source_exceptions": exceptions,
        "ordered": good,
        "reversed": wrong,
        "calendar_change": changed,
        "out_of_range_decimals_rejected": list(boundary_controls),
        "late_record": late,
        "duplicate_key": duplicate,
        "database_sha256_unchanged": previous,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("archive", "node", "importer", "verifier"):
        parser.add_argument("--" + name, type=lambda p: Path(p).resolve(strict=True), required=True)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-shape-publication-") as directory:
        print(json.dumps(exercise(args, Path(directory)), indent=2))


if __name__ == "__main__":
    main()
