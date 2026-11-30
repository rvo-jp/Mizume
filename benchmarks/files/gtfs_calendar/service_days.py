"""Derive calendar dates of operation from the independent GTFS source."""

from collections import defaultdict
import csv
from datetime import date
from heapq import merge
from itertools import groupby
import re


WEEK = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def checked_date(raw):
    if not raw or not re.fullmatch(r"[0-9]{8}", raw):
        raise ValueError(f"invalid GTFS date: {raw!r}")
    return date.fromisoformat(raw)


def service_id(row):
    value = row["service_id"]
    if not value or any(char in value for char in "\t\r\n"):
        raise ValueError(f"invalid service ID: {value!r}")
    return value


def departures_from_schedule(start, end, weekdays, removed):
    for ordinal in range(start.toordinal(), end.toordinal() + 1):
        value = date.fromordinal(ordinal)
        if weekdays[value.weekday()] == "1" and value not in removed:
            yield value


def service_days(feed, exception_rows):
    schedules = {}
    calendar = feed / "calendar.txt"
    if calendar.exists():
        with calendar.open(encoding="utf-8-sig", newline="") as source:
            for row in csv.DictReader(source, strict=True):
                service = service_id(row)
                start, end = checked_date(row["start_date"]), checked_date(row["end_date"])
                weekdays = tuple(row[day] for day in WEEK)
                if service in schedules or end < start or any(value not in {"0", "1"} for value in weekdays):
                    raise ValueError(f"invalid weekly service calendar: {service!r}")
                schedules[service] = start, end, weekdays

    added, removed = defaultdict(set), defaultdict(set)
    for service, day, kind in exception_rows:
        (added if kind == "1" else removed)[service].add(day)
    for service in sorted(schedules.keys() | added.keys()):
        weekly = schedules.get(service)
        scheduled = () if weekly is None else departures_from_schedule(*weekly, removed[service])
        for day, _ in groupby(merge(scheduled, sorted(added[service]))):
            yield service, day
