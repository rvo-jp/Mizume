"""Check the fixed-schedule, ordinary boarding view against its GTFS source."""

from argparse import ArgumentParser
import csv
from datetime import datetime, time
from filecmp import cmp
import json
from pathlib import Path
import re
from subprocess import run
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from .mbta_import import digest, unpack
from .service_days import checked_date, service_days


def records(path):
    with path.open(encoding="utf-8-sig", newline="") as source:
        yield from csv.DictReader(source, strict=True)


def departure_seconds(value):
    fields = re.fullmatch(r"([0-9]+):([0-5][0-9]):([0-5][0-9])", value)
    if fields is None:
        raise ValueError(f"invalid departure time: {value!r}")
    hours, minutes, seconds = map(int, fields.groups())
    return hours * 3600 + minutes * 60 + seconds


def write_reference(feed, output):
    frequencies = feed / "frequencies.txt"
    zones = {row["agency_timezone"] for row in records(feed / "agency.txt")}
    if len(zones) != 1 or (frequencies.exists() and next(records(frequencies), None) is not None):
        raise ValueError("this comparison requires one time zone and no frequency-based departures")
    timezone = ZoneInfo(zones.pop())
    exceptions = [
        (row["service_id"], checked_date(row["date"]), row["exception_type"])
        for row in records(feed / "calendar_dates.txt")
    ]
    dates = {}
    for service, day in service_days(feed, exceptions):
        noon = datetime.combine(day, time(12), tzinfo=timezone)
        dates.setdefault(service, []).append((day.isoformat(), int(noon.timestamp()) - 43200))
    services = {row["trip_id"]: row["service_id"] for row in records(feed / "trips.txt")}
    count = 0
    previous = ("", -1)
    with output.open("x", encoding="ascii", newline="\n") as stream:
        for row in records(feed / "stop_times.txt"):
            trip, stop, sequence = row["trip_id"], row["stop_id"], row["stop_sequence"]
            if not all(re.fullmatch(r"[ -~]+", value) for value in (trip, stop)) or not re.fullmatch(
                r"[0-9]+", sequence
            ):
                raise ValueError(f"this comparison requires ordinary ASCII IDs and an integer sequence: {trip!r}")
            number = int(sequence)
            if (trip, number) <= previous:
                raise ValueError(f"stop times must be sorted and unique: {(trip, number)!r}")
            previous = (trip, number)
            pickup, departure = row["pickup_type"], row["departure_time"]
            if pickup not in {"", "0", "1", "2", "3"}:
                raise ValueError(f"invalid pickup type: {pickup!r}")
            if pickup not in {"", "0"} or not departure:
                continue
            elapsed = departure_seconds(departure)
            prefix = f"{trip}\t{number}\t{stop}"
            days = dates.get(services[trip], ())
            stream.writelines(f"{prefix}\t{day}\t{base + elapsed}\n" for day, base in days)
            count += len(days)
    return count


def compare(args, directory):
    raw = directory / "feed"
    unpack(args.archive, raw, args.sha256)
    expected = directory / "expected.tsv"
    observed = directory / "observed.tsv"
    count = write_reference(raw, expected)
    if not count:
        raise ValueError("the comparison requires at least one expected departure")
    extractor = Path(__file__).with_name("departure_query.cjs")
    with observed.open("xb") as output:
        run([args.node, extractor, args.importer, args.database], stdout=output, timeout=180, check=True)
    return dict(
        status="matched" if cmp(expected, observed, shallow=False) else "data_mismatch",
        expected_departures=count,
        expected_bytes=expected.stat().st_size,
        expected_sha256=digest(expected),
        observed_sha256=digest(observed),
    )


def main():
    parser = ArgumentParser(description=__doc__)
    for name in ("archive", "database", "importer", "node"):
        parser.add_argument("--" + name, type=lambda value: Path(value).resolve(strict=True), required=True)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-departures-") as temporary:
        result = compare(args, Path(temporary))
    print(json.dumps(result, indent=2))
    return int(result["status"] != "matched")


if __name__ == "__main__":
    raise SystemExit(main())
