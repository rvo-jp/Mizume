"""Read an approved MBTA archive and prepare unjoined relations for one leg."""
from contextlib import contextmanager
import csv
from dataclasses import dataclass
from datetime import date, datetime
from hashlib import sha256
from io import BytesIO, TextIOWrapper
import os
from stat import S_ISREG
from zipfile import ZipFile


NETWORKS = {"Boat-F4": "ferry_f4", "CR-Fitchburg": "commuter_rail"}
FEED_LIMIT = 40 * 1024 * 1024
TABLE_LIMIT = 150 * 1024 * 1024



@contextmanager
def approved_archive(path, expected_digest):
    with open(path, "rb", opener=lambda name, flags: os.open(name, flags | os.O_NONBLOCK)) as stream:
        info = os.fstat(stream.fileno())
        if not S_ISREG(info.st_mode) or info.st_size > FEED_LIMIT:
            raise ValueError("the archive must be a bounded regular file")
        approved = stream.read(FEED_LIMIT + 1)
    if len(approved) > FEED_LIMIT or sha256(approved).hexdigest() != expected_digest:
        raise ValueError("the archive differs from the approved GTFS input")
    with ZipFile(BytesIO(approved)) as archive:
        yield archive


def rows(archive, table):
    name = table + ".txt"
    members = [info for info in archive.infolist() if info.filename == name]
    if len(members) != 1 or members[0].file_size > TABLE_LIMIT:
        raise ValueError(f"missing, repeated, or oversized GTFS table {table}")
    with archive.open(members[0]) as stream, TextIOWrapper(stream, encoding="utf-8-sig", newline="") as text:
        read = csv.DictReader(text, strict=True)
        if not read.fieldnames or len(set(read.fieldnames)) != len(read.fieldnames):
            raise ValueError(f"invalid fields in {table}")
        for row in read:
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f"invalid CSV row in {table}")
            yield row


def keyed(records, *fields):
    result = {}
    for row in records:
        key = tuple(row.get(field, "") for field in fields)
        if key in result or not key[0]:
            raise ValueError(f"invalid or duplicate {fields}: {key}")
        result[key] = row
    return result


def active_services(archive, day):
    weekday = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")[
        datetime.strptime(day, "%Y%m%d").weekday()]
    active = {row["service_id"] for row in rows(archive, "calendar")
              if row[weekday] == "1" and row["start_date"] <= day <= row["end_date"]}
    exceptions = keyed((r for r in rows(archive, "calendar_dates") if r["date"] == day),
                       "service_id")
    for (service,), exception in exceptions.items():
        match exception["exception_type"]:
            case "1":
                active.add(service)
            case "2":
                active.discard(service)
            case _:
                raise ValueError("invalid calendar exception")
    return active


def assert_feed_day(archive, day):
    info, = rows(archive, "feed_info")
    if not info["feed_start_date"] <= day <= info["feed_end_date"]:
        raise ValueError("the leg is outside this feed edition")


@dataclass(frozen=True)
class Leg:
    route: str
    trip: str
    origin: str
    destination: str
    day: str


@dataclass(frozen=True)
class FeedQuoteInputs:
    leg: Leg
    network: str
    stop_order: tuple[int, int]
    memberships: dict[str, frozenset[str]]
    rules: tuple[dict, ...]
    products: tuple[dict, ...]
    media: dict[str, dict]


def fare_rules(archive, network, all_areas):
    supported = []
    for row in rows(archive, "fare_leg_rules"):
        if not row["network_id"]:
            raise ValueError("network fallback rules are outside this archive profile")
        if row["network_id"] != network:
            continue
        if row.get("transfer_only", "") == "1":
            continue
        if "rule_priority" in row or row.get("transfer_only", "") not in ("", "0") or any(
            row.get(field) for field in ("from_timeframe_group_id", "to_timeframe_group_id")
        ):
            raise ValueError("conditional rules for this network require a wider fare model")
        supported.append(row)
    if network == "ferry_f4":
        if len(supported) != 1 or any(
            supported[0][column] for column in ("from_area_id", "to_area_id")
        ):
            raise ValueError("expected a single area-free ferry rule")
    elif not supported or not all(row["from_area_id"] and row["to_area_id"] for row in supported):
        raise ValueError("expected explicit commuter-rail area pairs")
    rule_key = ("network_id", "from_area_id", "to_area_id", "fare_product_id", "leg_group_id")
    keyed(supported, *rule_key)
    if any(
        row[column] and row[column] not in all_areas
        for row in supported for column in ("from_area_id", "to_area_id")
    ):
        raise ValueError("unknown area identifier")
    return tuple(supported)


def fare_products(archive, needed):
    products = tuple(keyed(rows(archive, "fare_products"), "fare_product_id", "fare_media_id").values())
    media = {key[0]: row for key, row in keyed(rows(archive, "fare_media"), "fare_media_id").items()}
    if "cash" not in media or media["cash"]["fare_media_type"] != "0":
        raise ValueError("the approved cash medium is missing")
    if not needed <= {p["fare_product_id"] for p in products}:
        raise ValueError("a fare rule has an unknown product")
    if any((product["fare_media_id"] and product["fare_media_id"] not in media)
           or product["currency"] != "USD" or product.get("rider_category_id")
           for product in products):
        raise ValueError("unsupported media, currency or rider category")
    return products, media


def prepare(path, expected_digest, leg):
    if date.fromisoformat(leg.day).isoformat() != leg.day or leg.origin == leg.destination:
        raise ValueError("invalid day or stop pair")
    day = leg.day.replace("-", "")
    with approved_archive(path, expected_digest) as archive:
        assert_feed_day(archive, day)
        trip, = (row for row in rows(archive, "trips") if row["trip_id"] == leg.trip)
        if trip["route_id"] != leg.route or trip["service_id"] not in active_services(archive, day):
            raise ValueError("the trip does not run on this route and day")
        route, = (row for row in rows(archive, "routes") if row["route_id"] == leg.route)
        network = route["network_id"]
        if NETWORKS.get(leg.route) != network:
            raise ValueError("this route network is outside the one-leg profile")
        stops = keyed((row for row in rows(archive, "stop_times")
                       if row["trip_id"] == leg.trip and row["stop_id"] in (leg.origin, leg.destination)),
                      "stop_id")
        origin, destination = stops[(leg.origin,)], stops[(leg.destination,)]
        order = int(origin["stop_sequence"]), int(destination["stop_sequence"])
        if order[0] >= order[1] or origin["pickup_type"] not in ("", "0") or destination["drop_off_type"] not in ("", "0"):
            raise ValueError("the trip does not permit this one-leg pickup and alighting")

        members = {leg.origin: set(), leg.destination: set()}
        for row in rows(archive, "stop_areas"):
            if row["stop_id"] in members:
                members[row["stop_id"]].add(row["area_id"])
        all_areas = {row["area_id"] for row in rows(archive, "areas")}
        if any(not areas <= all_areas for areas in members.values()):
            raise ValueError("unknown stop area identifier")
        supported = fare_rules(archive, network, all_areas)
        if network == "ferry_f4" and any(members.values()):
            raise ValueError("expected area-free ferry stops")
        products, media = fare_products(archive, {row["fare_product_id"] for row in supported})

    return FeedQuoteInputs(leg, network, order, {key: frozenset(value) for key, value in members.items()},
                           tuple(supported), products, media)
