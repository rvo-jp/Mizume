"""Generate the independent ordinary-boarding observation from the original GTFS files."""

import csv
from datetime import datetime, time
from pathlib import Path
import re
import sys
from zoneinfo import ZoneInfo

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


def write_reference(feed, stream):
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


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="ascii", newline="\n")
    if not write_reference(Path(sys.argv[1]), sys.stdout):
        raise ValueError("the comparison requires at least one expected departure")
