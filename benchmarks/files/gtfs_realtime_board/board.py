"""Publish an offline observation of MBTA boarding departures and predictions."""
import argparse
import csv
from datetime import datetime, time
from hashlib import sha256
from io import TextIOWrapper
import json
import os
from pathlib import Path
import re
import stat
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from zipfile import BadZipFile, ZipFile
from zoneinfo import ZoneInfo

from google.protobuf.message import DecodeError
from google.transit import gtfs_realtime_pb2 as gtfs

from benchmarks.files.gtfs_calendar.departure_reference import departure_seconds
from benchmarks.files.gtfs_calendar.service_days import checked_date, service_days
from benchmarks.files.gtfs_calendar.shape_publication import publication_lock
from benchmarks.files.gtfs_realtime_board.core import Event, Stop, Trip, load


LIMITS = {
    "schedule": 64 << 20,
    "realtime": 8 << 20,
    "table": 256 << 20,
    "report": 1 << 20,
}
SCHEMA = "mbta-boarding-observation-1"
DAY_ZONE = "America/New_York"
MAX_EPOCH = (1 << 63) - 1


def snapshot(path, destination, approved, limit):
    if not re.fullmatch(r"[0-9a-f]{64}", approved):
        raise ValueError("an approved SHA-256 must have 64 lowercase hex digits")
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    digest = sha256()
    with os.fdopen(descriptor, "rb") as source, destination.open("xb") as copy:
        identity = os.fstat(source.fileno())
        if not stat.S_ISREG(identity.st_mode) or identity.st_size > limit:
            raise ValueError(f"unexpected input type or size: {path}")
        remaining = limit
        while block := source.read(min(remaining + 1, 64 << 10)):
            if len(block) > remaining:
                raise ValueError(f"input grew beyond the limit: {path}")
            copy.write(block)
            digest.update(block)
            remaining -= len(block)
    if digest.hexdigest() != approved:
        raise ValueError(f"input identity mismatch: {path}")
    return identity.st_dev, identity.st_ino


def members(archive):
    entries = archive.infolist()
    names = {entry.filename: entry for entry in entries}
    if len(entries) != len(names):
        raise ValueError("the schedule archive contains duplicate member names")
    return names


def rows(archive, names, member):
    if member not in names or names[member].file_size > LIMITS["table"]:
        raise ValueError(f"missing or oversized schedule table: {member}")
    with archive.open(names[member]) as source:
        yield from csv.DictReader(TextIOWrapper(source, encoding="utf-8-sig", newline=""), strict=True)


def timetable(path, scratch, requested_day, start, end, selected_stops):
    departures = {}
    first_stops = {}
    with ZipFile(path) as archive:
        names = members(archive)
        info = list(rows(archive, names, "feed_info.txt"))
        if len(info) != 1 or not checked_date(info[0]["feed_start_date"]) <= requested_day <= checked_date(
                info[0]["feed_end_date"]):
            raise ValueError("the schedule feed does not cover the requested service day")
        zones = {row["agency_timezone"] for row in rows(archive, names, "agency.txt")}
        if zones != {DAY_ZONE} or ("frequencies.txt" in names and next(
                rows(archive, names, "frequencies.txt"), None) is not None):
            raise ValueError("this observation requires the MBTA time zone and fixed departures")
        known_stops = {row["stop_id"] for row in rows(archive, names, "stops.txt")}
        if not selected_stops <= known_stops:
            raise ValueError("the schedule does not recognize every requested stop")
        if "calendar.txt" in names:
            if names["calendar.txt"].file_size > 4 << 20:
                raise ValueError("the weekly calendar exceeds 4 MiB")
            (scratch / "calendar.txt").write_bytes(archive.read(names["calendar.txt"]))
        exceptions = [(row["service_id"], checked_date(row["date"]), row["exception_type"])
                      for row in rows(archive, names, "calendar_dates.txt")]
        if any(kind not in ("1", "2") for _, _, kind in exceptions):
            raise ValueError("the schedule contains an unknown type of calendar exception")
        active = {service for service, day in service_days(scratch, exceptions) if day == requested_day}
        trips = {row["trip_id"]: row["route_id"] for row in rows(archive, names, "trips.txt")
                 if row["service_id"] in active}
        noon = datetime.combine(requested_day, time(12), tzinfo=ZoneInfo(DAY_ZONE))
        base = int(noon.timestamp()) - 43_200
        for row in rows(archive, names, "stop_times.txt"):
            stop, trip = row["stop_id"], row["trip_id"]
            if trip not in trips:
                continue
            sequence = int(row["stop_sequence"])
            if sequence < 0:
                raise ValueError("negative stop sequence in the timetable")
            first = first_stops.get(trip)
            if first is None or sequence < first[0]:
                first_stops[trip] = sequence, row["departure_time"]
            if stop not in selected_stops or row["pickup_type"] not in ("", "0"):
                continue
            if not row["departure_time"]:
                continue
            scheduled = base + departure_seconds(row["departure_time"])
            if not start <= scheduled < end:
                continue
            key = trip, sequence
            if key in departures:
                raise ValueError("duplicate stop sequence in the timetable")
            departures[key] = {"trip": trip, "route": trips[trip], "stop": stop, "sequence": sequence,
                               "scheduled_epoch": scheduled}
    return departures, first_stops, info[0]["feed_version"], known_stops


def realtime(path, day, as_of, departure_keys, first_stops, schedule_version):
    message = gtfs.FeedMessage.FromString(path.read_bytes())
    if not message.IsInitialized():
        raise ValueError("incomplete realtime message")
    header = message.header
    if (header.gtfs_realtime_version != "2.0" or not header.HasField("incrementality")
            or header.incrementality != gtfs.FeedHeader.FULL_DATASET):
        raise ValueError("expected a complete GTFS Realtime 2.0 snapshot")
    if header.HasField("feed_version") and header.feed_version != schedule_version:
        raise ValueError("the realtime snapshot names a different schedule version")
    timestamp = header.timestamp
    if not header.HasField("timestamp") or timestamp == 0 or not 0 <= as_of - timestamp <= 300:
        raise ValueError("prediction snapshot is future-dated or over five minutes old")
    selected_trips = {trip for trip, sequence in departure_keys}
    updates = {}
    for entity in message.entity:
        if entity.is_deleted or not entity.HasField("trip_update"):
            raise ValueError("unexpected entity in the full trip updates feed")
        update = entity.trip_update
        trip = update.trip
        if trip.trip_id not in selected_trips:
            continue
        if not trip.HasField("start_date"):
            raise ValueError("a selected trip update did not specify its service date")
        if trip.start_date != day:
            continue
        if trip.trip_id in updates:
            raise ValueError("ambiguous repeated update for a selected trip and date")
        if trip.schedule_relationship not in (gtfs.TripDescriptor.SCHEDULED, gtfs.TripDescriptor.CANCELED):
            raise ValueError("unsupported schedule relationship for a selected trip")
        if trip.HasField("start_time"):
            _, first_departure = first_stops[trip.trip_id]
            if not first_departure or departure_seconds(trip.start_time) != departure_seconds(first_departure):
                raise ValueError("a trip update disagrees with the first scheduled departure")
        changes = {}
        for stop in update.stop_time_update:
            if not stop.HasField("stop_sequence") or stop.stop_sequence in changes:
                raise ValueError("missing or repeated sequence in a selected trip update")
            changes[stop.stop_sequence] = stop
        updates[trip.trip_id] = trip, changes
    return timestamp, updates


def facts(row, update, known_stops):
    scheduled = row["scheduled_epoch"]
    if update is None:
        return (Trip.ABSENT, Stop.ABSENT, Event.ABSENT, scheduled, 0, 0), None
    trip, stops = update
    if trip.route_id and trip.route_id != row["route"]:
        raise ValueError("a trip update disagrees with the scheduled route")
    if trip.schedule_relationship == gtfs.TripDescriptor.CANCELED:
        return (Trip.CANCELED, Stop.ABSENT, Event.ABSENT, scheduled, 0, 0), None
    stop = stops.get(row["sequence"])
    if stop is None:
        return (Trip.SCHEDULED, Stop.ABSENT, Event.ABSENT, scheduled, 0, 0), None
    relation = gtfs.TripUpdate.StopTimeUpdate
    stop_state = {
        relation.SCHEDULED: Stop.SCHEDULED, relation.SKIPPED: Stop.SKIPPED, relation.NO_DATA: Stop.NO_DATA,
    }.get(stop.schedule_relationship)
    if stop_state is None:
        raise ValueError("unsupported schedule relationship for a selected stop")
    assigned = stop.stop_time_properties.assigned_stop_id
    if assigned and assigned not in known_stops:
        raise ValueError("a stop update names an unknown assigned stop")
    if stop.stop_id and stop.stop_id != (assigned or row["stop"]):
        raise ValueError("a stop update disagrees with the scheduled or assigned stop")
    if stop_state == Stop.SCHEDULED and assigned and assigned != row["stop"]:
        stop_state = Stop.REASSIGNED
    departure = stop.departure
    if stop_state != Stop.SCHEDULED:
        event, absolute, delay, uncertainty = Event.ABSENT, 0, 0, None
    else:
        if departure.HasField("time"):
            if departure.time <= 0:
                raise ValueError("invalid absolute prediction epoch")
            event, absolute, delay = Event.TIME, departure.time, 0
        elif departure.HasField("delay"):
            event, absolute, delay = Event.DELAY, 0, departure.delay
        else:
            event, absolute, delay = Event.ABSENT, 0, 0
        uncertainty = departure.uncertainty if departure.HasField("uncertainty") else None
    return (Trip.SCHEDULED, stop_state, event, scheduled, absolute, delay), uncertainty


def render(query, timestamp, schedule_sha256, realtime_sha256, departures, updates, known_stops, classify):
    observations = []
    for row in sorted(departures.values(), key=lambda row: (
            row["stop"], row["scheduled_epoch"], row["trip"], row["sequence"])):
        raw, uncertainty = facts(row, updates.get(row["trip"]), known_stops)
        state, estimate = classify(*raw)
        observations.append(row | {"state": state, "estimated_epoch": estimate, "uncertainty": uncertainty})
    return {"schema": SCHEMA, "query": query, "snapshot_epoch": timestamp,
            "schedule_sha256": schedule_sha256, "realtime_sha256": realtime_sha256,
            "departures": observations}


def prior_report(path, identities):
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    with os.fdopen(descriptor, "rb") as previous:
        identity = os.fstat(previous.fileno())
        if not stat.S_ISREG(identity.st_mode) or (identity.st_dev, identity.st_ino) in identities:
            raise ValueError("the output is not a separate regular file")
        raw = previous.read(LIMITS["report"] + 1)
        if len(raw) > LIMITS["report"]:
            raise ValueError("the previous observation exceeds the report limit")
    report = json.loads(raw)
    if type(report["snapshot_epoch"]) is not int or report["snapshot_epoch"] <= 0:
        raise ValueError("the destination has an invalid snapshot timestamp")
    return report


def publish(destination, report, identities):
    content = (json.dumps(report, separators=(",", ":"), sort_keys=True) + "\n").encode()
    if len(content) > LIMITS["report"]:
        raise ValueError("the observation exceeds the report limit")
    with publication_lock(destination.parent):
        old = prior_report(destination, identities)
        if old is not None:
            if (old["schema"], old["query"], old["schedule_sha256"]) != (
                    report["schema"], report["query"], report["schedule_sha256"]):
                raise ValueError("the destination belongs to a different schedule or query")
            if old == report:
                return False
            if old["snapshot_epoch"] >= report["snapshot_epoch"]:
                raise ValueError("the destination already has an equal or newer snapshot")
        with NamedTemporaryFile(dir=destination.parent, prefix=".departure-", delete=False) as output:
            temporary = Path(output.name)
            try:
                output.write(content)
                output.flush()
                os.fsync(output.fileno())
                output.close()
                os.replace(temporary, destination)
            finally:
                temporary.unlink(missing_ok=True)
    return True


def prepare(args):
    day = checked_date(args.day)
    if not 0 < args.start < args.end <= MAX_EPOCH or args.end - args.start > 10_800:
        raise ValueError("choose a positive signed-64-bit window of at most three hours")
    if not 0 < args.as_of <= MAX_EPOCH:
        raise ValueError("choose a positive signed-64-bit observation time")
    if not 1 <= len(args.stop) <= 16 or len(set(args.stop)) != len(args.stop):
        raise ValueError("choose between one and sixteen distinct stops")
    stops = set(args.stop)
    query = {"date": args.day, "start_epoch": args.start, "end_epoch": args.end, "stops": sorted(stops)}
    with TemporaryDirectory(prefix="mbta-board-") as work:
        directory = Path(work)
        static_copy, realtime_copy = directory / "schedule.zip", directory / "updates.pb"
        schedule = snapshot(args.schedule, static_copy, args.schedule_sha256, LIMITS["schedule"])
        feed = snapshot(args.updates, realtime_copy, args.updates_sha256, LIMITS["realtime"])
        departures, first_stops, schedule_version, known_stops = timetable(
            static_copy, directory, day, args.start, args.end, stops,
        )
        timestamp, updates = realtime(realtime_copy, args.day, args.as_of, departures, first_stops, schedule_version)
        report = render(query, timestamp, args.schedule_sha256, args.updates_sha256, departures, updates,
                        known_stops, load(args.library.resolve(strict=True)))
    return report, {schedule, feed}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("schedule", "updates", "library", "output"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    for name in ("schedule-sha256", "updates-sha256", "day"):
        parser.add_argument(f"--{name}", required=True)
    for name in ("as-of", "start", "end"):
        parser.add_argument(f"--{name}", required=True, type=int)
    parser.add_argument("--stop", action="append", required=True)
    args = parser.parse_args()
    try:
        report, identities = prepare(args)
        publish(args.output, report, identities)
    except (BadZipFile, DecodeError, OSError, TypeError, KeyError, ValueError) as error:
        print(f"gtfs-realtime-board: {error}", file=sys.stderr)
        return 65
    return 0


if __name__ == "__main__":
    sys.exit(main())
