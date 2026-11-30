"""Require the native verifier to accept an imported database before replacing it."""

import argparse
from contextlib import contextmanager
import csv
from decimal import Decimal, InvalidOperation
from fcntl import LOCK_EX, flock
from itertools import groupby
import json
import os
from pathlib import Path
import re
from shutil import copyfile
from struct import pack
from subprocess import run
from tempfile import TemporaryDirectory

from .departures import compare_departures
from .fare_products import prepare_fares
from .mbta_import import InvalidRecord, digest, import_feed, normalize_csv, sort_shapes_in_aggregate, unpack

from .service_days import checked_date, service_days, service_id
from .stop_times import append_stop_times
from .toolkit import add_tool_options, resolve_tools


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
                kind = row["exception_type"]
                if kind not in {"1", "2"}:
                    raise ValueError(f"invalid calendar exception: {row!r}")
                calendar.append((service_id(row), checked_date(row["date"]), kind))
        for service, day, kind in sorted(calendar):
            file.write(f"calendar\t{service}\t{day}\t{kind}\n")
        day_count = 0
        for service, day in service_days(feed, calendar):
            file.write(f"service_day\t{service}\t{day}\n")
            day_count += 1
    return len(points), len(calendar), day_count


def publish(args, importer, raw, expected, destination, expected_count, *,
            fare_input=None, include_stop_times=False, verify_departures=False, expected_error=None):
    with TemporaryDirectory(prefix="pending-", dir=destination.parent) as directory:
        stage = Path(directory)
        feed = stage / "feed"
        normalize_csv(raw, feed, calendar_checker=args.calendar_checker)
        database = stage / "candidate.duckdb"
        imported = import_feed(args, importer, feed, database, expected_error)
        if imported["status"] != 0:
            return {"status": "import_failed", "import": imported}
        checks = approved_checks(fare_input is not None, include_stop_times, verify_departures)
        if checks:
            loader = Path(__file__).with_name("prepare_handoff.cjs")
            run([args.node, loader, importer, database, fare_input or "", *checks], timeout=30, check=True)
        result = check_candidate(args, importer, database, expected, destination, expected_count,
                                 checks=checks, departures_from=raw if verify_departures else None)
        return {"import": imported, **result}


def approved_checks(include_fares, include_stop_times, include_departures=False):
    return [name for enabled, name in (
        (include_fares, "fare_products"),
        (include_stop_times, "stop_times"),
        (include_departures, "scheduled_departures"),
    ) if enabled]


@contextmanager
def publication_lock(directory):
    # The directory inode stays the same across replacement of the database.
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        flock(descriptor, LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def check_destination(node, extract, importer, destination, checks):
    wal = destination.with_name(destination.name + ".wal")
    if destination.is_symlink() or os.path.lexists(wal):
        raise ValueError("the destination is a symbolic link or still has a DuckDB write-ahead log")
    if destination.exists():
        prior = run([node, extract, importer, destination, "check-destination", *checks],
                    capture_output=True, text=True, timeout=30)
        if prior.returncode:
            diagnostic = prior.stderr.partition("\n")[0] or f"exit {prior.returncode}"
            raise ValueError(f"cannot retain the previous database checks: {diagnostic}")


def check_candidate(args, importer, database, expected, destination, expected_count, *,
                    checks=(), departures_from=None):
    if ("scheduled_departures" in checks) != (departures_from is not None):
        raise ValueError("the scheduled-departure check requires the original feed directory")
    if os.path.lexists(database.with_name(database.name + ".wal")):
        raise ValueError("the candidate still has a DuckDB write-ahead log")
    extract = Path(__file__).with_name("database_values.cjs")
    with publication_lock(destination.parent):
        check_destination(args.node, extract, importer, destination, checks)
    actual = database.parent / "observed.tsv"
    extraction = [args.node, extract, importer, database, *checks]
    with actual.open("xb") as output:
        run(extraction, stdout=output, timeout=180, check=True)
    result = run([args.verifier, expected, actual], capture_output=True, timeout=30)
    if result.returncode not in (0, 1) or result.stderr:
        raise ValueError(f"the native verifier failed: {result.returncode} {result.stderr!r}")
    comparison = json.loads(result.stdout)
    report = {"status": "data_mismatch", "comparison": comparison}
    if result.returncode == 1:
        return report
    complete = {"matched": expected_count, "changed": 0, "left_only": 0,
                "right_only": 0, "first_difference": None}
    if comparison != complete:
        raise ValueError(f"the verifier did not report a complete match: {comparison!r}")
    if departures_from is not None:
        departures = compare_departures(departures_from, database, importer, args.node,
                                       scratch=database.parent)
        report["departures"] = departures
        if departures["status"] != "matched":
            return dict(report, status="departure_check_failed")
    with publication_lock(destination.parent):
        check_destination(args.node, extract, importer, destination, checks)
        database.replace(destination)
    return dict(report, status="published")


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
    expected = directory / "source-values.tsv"
    points, exceptions, days = source_observations(raw, expected)
    fare_input = directory / "fare-products.csv" if args.fare_checker else None
    fares = 0 if fare_input is None else prepare_fares(
        args.fare_checker, raw / "fare_products.txt", fare_input, expected,
    )
    first_stop = points + exceptions + days + fares + 1
    stops = None
    if args.stop_time_projector:
        stops = append_stop_times(args.stop_time_projector, raw / "stop_times.txt", expected)
    comparisons = points + exceptions + days + fares + (stops["rows"] if stops else 0)
    options = dict(fare_input=fare_input, include_stop_times=stops is not None)
    checks = approved_checks(fare_input is not None, stops is not None)

    forward = directory / "forward"
    reverse = directory / "reverse"
    sort_shapes_in_aggregate(args.importer, forward)
    sort_shapes_in_aggregate(args.importer, reverse, descending=True)
    database = directory / "published.duckdb"
    good = publish(args, forward, raw, expected, database, comparisons, **options)
    if good["status"] != "published" or good["comparison"]["matched"] != comparisons:
        raise ValueError(f"an ordered candidate was not published: {good!r}")
    previous = digest(database)
    wrong = publish(args, reverse, raw, expected, database, comparisons, **options)
    differences = wrong.get("comparison", {})
    if (wrong["status"] != "data_mismatch"
            or differences["matched"] + differences["changed"] != comparisons
            or differences["left_only"] or differences["right_only"]
            or digest(database) != previous):
        raise ValueError("a database with reversed points changed the published database")

    controls = {"calendar": points + 1, "service-day": None}
    if fares:
        controls["fare"] = points + exceptions + days + 1
    if stops:
        controls["stop-time"] = None
    changes = {}
    for target, position in controls.items():
        with TemporaryDirectory(prefix=f"wrong-{target}-", dir=directory) as control:
            candidate = Path(control) / "candidate.duckdb"
            copyfile(database, candidate)
            mutate = Path(__file__).with_name("change_observed_value.cjs")
            mutation = run([args.node, mutate, forward, candidate, target], capture_output=True,
                           timeout=30, check=True)
            if target == "stop-time":
                try:
                    check_candidate(args, forward, candidate, expected, database, comparisons,
                                    checks=approved_checks(fare_input is not None, False))
                except ValueError as error:
                    if "--stop-time-projector" not in str(error) or digest(database) != previous:
                        raise
                    changes["omitted_stop_time_check"] = {
                        "status": "rejected", "diagnostic": str(error),
                    }
                else:
                    raise ValueError("an omitted check replaced the previously verified database")
            changed = check_candidate(args, forward, candidate, expected, database, comparisons,
                                      checks=checks)
            receipt = changed["comparison"]
            if target == "stop-time":
                effect = json.loads(mutation.stdout)
                position = receipt["first_difference"]
                if (not effect["same_epoch"] or effect["calendar_day"] == effect["time_of_day"]
                        or effect["changed"] != 1 or position is None or not first_stop <= position <= comparisons):
                    raise ValueError(f"the mutation did not isolate the representation difference: {effect!r}")
                changed["service_time_arithmetic"] = effect
            if target == "service-day":
                impact = json.loads(mutation.stdout)
                position = receipt["first_difference"]
                if (impact["visible_before"] == 0 or impact["visible_after"] != 0
                        or position is None or not points + exceptions < position <= points + exceptions + days):
                    raise ValueError(f"the service-day modification did not isolate downstream departures: {impact!r}")
                changed["consumer_impact"] = impact
            if (changed["status"] != "data_mismatch"
                    or receipt != {"matched": comparisons - 1, "changed": 1,
                                   "first_difference": position, "left_only": 0, "right_only": 0}
                    or digest(database) != previous):
                raise ValueError(f"changing a {target} value without changing the counts replaced the database")
            changes[f"{target}_change"] = changed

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
        publish(args, forward, malformed, expected, database, comparisons, **options)
    except InvalidRecord as error:
        late = {"table": error.table, "record": error.record}
    else:
        raise ValueError("a malformed record was accepted")
    if late != {"table": "stop_times", "record": 2760650} or digest(database) != previous:
        raise ValueError("late input did not preserve the published database")

    duplicated = repeat_calendar_date(raw, directory / "duplicate")
    duplicate = publish(args, forward, duplicated, expected, database, comparisons,
                        expected_error="duplicate key", **options)
    if duplicate["status"] != "import_failed" or digest(database) != previous:
        raise ValueError("a failed import changed the published database")
    return {
        "verifier_sha256": digest(args.verifier),
        "source_points": points,
        "source_exceptions": exceptions,
        "source_service_days": days,
        "ordered": good,
        "reversed": wrong,
        **changes,
        **({"source_fares": fares} if fare_input is not None else {}),
        **({"source_stop_times": stops} if stops else {}),
        "out_of_range_decimals_rejected": list(boundary_controls),
        "late_record": late,
        "duplicate_key": duplicate,
        "database_sha256_unchanged": previous,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("archive", "node", "importer"):
        parser.add_argument("--" + name, type=lambda p: Path(p).resolve(strict=True), required=True)
    add_tool_options(parser)
    args = parser.parse_args()
    try:
        resolve_tools(args)
    except (OSError, ValueError) as error:
        parser.exit(1, json.dumps({"status": "failed", "error": str(error)}) + "\n")
    with TemporaryDirectory(prefix="mizume-shape-publication-") as directory:
        print(json.dumps(exercise(args, Path(directory)), indent=2))


if __name__ == "__main__":
    main()
