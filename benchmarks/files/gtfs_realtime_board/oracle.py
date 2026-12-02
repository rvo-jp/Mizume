"""Independently derive the report with SQLite over the original input files."""
import csv
from datetime import date, datetime, timedelta
from io import TextIOWrapper
from pathlib import Path
import sqlite3
from zipfile import ZipFile
from zoneinfo import ZoneInfo

from google.transit import gtfs_realtime_pb2 as gtfs


def table(archive, name):
    with archive.open(name) as source:
        return list(csv.DictReader(TextIOWrapper(source, encoding="utf-8-sig", newline="")))


def offset(value):
    hour, minute, second = map(int, value.split(":"))
    return timedelta(hours=hour, minutes=minute, seconds=second)


QUERY = """
WITH eligible AS (
    SELECT s.stop, t.route, s.trip, s.seq, s.scheduled
    FROM schedule s JOIN trips t USING (trip)
    WHERE t.service IN (SELECT service FROM active)
), classified AS (
    SELECT e.*, CASE
        WHEN t.trip IS NULL THEN 'no_trip_update'
        WHEN t.canceled THEN 'canceled'
        WHEN p.seq IS NULL THEN 'no_stop_update'
        WHEN p.stop_state = 1 THEN 'skipped'
        WHEN p.stop_state = 2 THEN 'no_data'
        WHEN p.assigned <> '' AND p.assigned <> e.stop THEN 'reassigned'
        WHEN p.epoch IS NULL AND p.delay IS NULL THEN 'no_departure'
        ELSE 'estimated'
    END AS state, p.epoch AS observed, p.delay, p.uncertainty
    FROM eligible e
    LEFT JOIN changes t ON t.trip = e.trip
    LEFT JOIN predictions p ON p.trip = e.trip AND p.seq = e.seq
)
SELECT stop, route, trip, seq AS sequence, scheduled AS scheduled_epoch, state,
       CASE WHEN state = 'estimated'
            THEN COALESCE(observed, scheduled + delay) END AS estimated_epoch,
       CASE WHEN state IN ('estimated', 'no_departure') THEN uncertainty END AS uncertainty
FROM classified ORDER BY stop, scheduled, trip, seq
"""


def expected(schedule, updates, query):
    day = date.fromisoformat(query["date"])
    zone = ZoneInfo("America/New_York")
    noon = datetime(day.year, day.month, day.day, 12, tzinfo=zone).timestamp()
    weekday = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")[day.weekday()]
    stops = set(query["stops"])
    with sqlite3.connect(":memory:") as db, ZipFile(schedule) as archive:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE active(service TEXT PRIMARY KEY);
            CREATE TABLE trips(trip TEXT PRIMARY KEY, route TEXT, service TEXT);
            CREATE TABLE schedule(stop TEXT, trip TEXT, seq INTEGER, scheduled INTEGER);
            CREATE TABLE changes(trip TEXT PRIMARY KEY, canceled INTEGER);
            CREATE TABLE predictions(trip TEXT, seq INTEGER, stop_state INTEGER,
                assigned TEXT, epoch INTEGER, delay INTEGER, uncertainty INTEGER,
                PRIMARY KEY (trip, seq));
        """)
        active = set()
        if "calendar.txt" in archive.namelist():
            active.update(entry["service_id"] for entry in table(archive, "calendar.txt")
                          if entry["start_date"] <= query["date"] <= entry["end_date"]
                          and entry[weekday] == "1")
        for row in table(archive, "calendar_dates.txt"):
            if row["date"] == query["date"]:
                if row["exception_type"] == "1":
                    active.add(row["service_id"])
                else:
                    active.discard(row["service_id"])
        db.executemany("INSERT INTO active VALUES (?)", ((value,) for value in active))
        db.executemany("INSERT INTO trips VALUES (?, ?, ?)",
                       ((row["trip_id"], row["route_id"], row["service_id"])
                        for row in table(archive, "trips.txt")))
        with archive.open("stop_times.txt") as source:
            for row in csv.DictReader(TextIOWrapper(source, encoding="utf-8-sig", newline="")):
                if row["stop_id"] not in stops or row["pickup_type"] not in ("", "0") or not row["departure_time"]:
                    continue
                epoch = int(noon - 43200 + offset(row["departure_time"]).total_seconds())
                if query["start_epoch"] <= epoch < query["end_epoch"]:
                    db.execute("INSERT INTO schedule VALUES (?, ?, ?, ?)",
                               (row["stop_id"], row["trip_id"], int(row["stop_sequence"]), epoch))
        message = gtfs.FeedMessage.FromString(Path(updates).read_bytes())
        StopUpdate = gtfs.TripUpdate.StopTimeUpdate
        for entity in message.entity:
            update = entity.trip_update
            trip = update.trip
            if trip.start_date != query["date"] or trip.schedule_relationship not in (
                    gtfs.TripDescriptor.SCHEDULED, gtfs.TripDescriptor.CANCELED):
                continue
            db.execute("INSERT INTO changes VALUES (?, ?)",
                       (trip.trip_id, trip.schedule_relationship == gtfs.TripDescriptor.CANCELED))
            for stop in update.stop_time_update:
                departure = stop.departure
                stop_state = {
                    StopUpdate.SKIPPED: 1,
                    StopUpdate.NO_DATA: 2,
                }.get(stop.schedule_relationship, 0)
                db.execute("INSERT INTO predictions VALUES (?, ?, ?, ?, ?, ?, ?)", (
                    trip.trip_id, stop.stop_sequence, stop_state, stop.stop_time_properties.assigned_stop_id,
                    departure.time if departure.HasField("time") else None,
                    departure.delay if departure.HasField("delay") else None,
                    departure.uncertainty if departure.HasField("uncertainty") else None,
                ))
        return [dict(row) for row in db.execute(QUERY)]
