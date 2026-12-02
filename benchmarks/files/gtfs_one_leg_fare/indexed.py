"""Prepare a read-only one-day SQLite catalog without precomputing any fares."""
import argparse
from datetime import date
from hashlib import file_digest
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import perf_counter

from .kernel import MAX_AMOUNT_BYTES, MAX_PRICE_BYTES, MAX_ROWS
from .quote import symbols
from .wire import DEFAULT_SCHEMA
from .source import (
    NETWORKS, active_services, approved_archive, assert_feed_day, fare_products, fare_rules, keyed, rows,
)


SCHEMA = f"""
PRAGMA foreign_keys = ON;
PRAGMA user_version = 1;
CREATE TABLE feed (archive_sha TEXT NOT NULL, service_day TEXT NOT NULL, cash INTEGER NOT NULL) STRICT;
CREATE TABLE network (id TEXT PRIMARY KEY) STRICT;
CREATE TABLE route (id TEXT PRIMARY KEY, network TEXT NOT NULL REFERENCES network(id)) STRICT;
CREATE TABLE trip (id TEXT PRIMARY KEY, route TEXT NOT NULL REFERENCES route(id)) STRICT;
CREATE TABLE boarding (
    trip TEXT NOT NULL REFERENCES trip(id), sequence INTEGER NOT NULL CHECK(sequence >= 0),
    stop TEXT NOT NULL, pickup INTEGER NOT NULL CHECK(pickup IN (0,1)),
    dropoff INTEGER NOT NULL CHECK(dropoff IN (0,1)), PRIMARY KEY(trip, sequence)
) STRICT, WITHOUT ROWID;
CREATE INDEX boarding_stop ON boarding(trip, stop);
CREATE TABLE membership (
    stop TEXT NOT NULL, area INTEGER NOT NULL CHECK(area BETWEEN 1 AND {DEFAULT_SCHEMA["highest_area_bit"]}), PRIMARY KEY(stop, area)
) STRICT, WITHOUT ROWID;
CREATE TABLE product (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE) STRICT;
CREATE TABLE leg_group (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE) STRICT;
CREATE TABLE rule (
    network TEXT NOT NULL REFERENCES network(id), origin INTEGER NOT NULL,
    destination INTEGER NOT NULL, product INTEGER NOT NULL REFERENCES product(id),
    leg_group INTEGER NOT NULL REFERENCES leg_group(id),
    PRIMARY KEY(network, origin, destination, product, leg_group)
) STRICT, WITHOUT ROWID;
CREATE TABLE offer (
    product INTEGER NOT NULL REFERENCES product(id), medium INTEGER NOT NULL,
    amount TEXT NOT NULL, PRIMARY KEY(product, medium)
) STRICT, WITHOUT ROWID;
"""


def add_feed(db, source, approval, day):
    assert_feed_day(source, day)
    eligible = active_services(source, day)
    scoped_routes = (row for row in rows(source, "routes") if row["route_id"] in NETWORKS)
    routes = {key[0]: row["network_id"] for key, row in keyed(scoped_routes, "route_id").items()}
    if routes != NETWORKS:
        raise ValueError("the catalog requires the approved route networks")
    trips = {key[0]: row["route_id"] for key, row in keyed(
        (row for row in rows(source, "trips") if row["route_id"] in routes and row["service_id"] in eligible),
        "trip_id",
    ).items()}
    all_areas = {key[0] for key in keyed(rows(source, "areas"), "area_id")}
    areas = symbols(all_areas)
    if len(areas) > DEFAULT_SCHEMA["highest_area_bit"]:
        raise ValueError("too many area identifiers for this catalog")
    rules_by_network = [fare_rules(source, network, all_areas) for network in routes.values()]
    all_rules = [row for rules in rules_by_network for row in rules]
    offers, media_table = fare_products(source, {row["fare_product_id"] for row in all_rules})
    amounts = [offer["amount"].encode("ascii") for offer in offers]
    if (any(len(rules) > MAX_ROWS for rules in rules_by_network) or len(offers) > MAX_ROWS
            or any(not 0 < len(value) <= MAX_PRICE_BYTES for value in amounts)
            or sum(map(len, amounts)) > MAX_AMOUNT_BYTES):
        raise ValueError("the catalog exceeds the native fare wire limits")
    products = symbols(row["fare_product_id"] for row in offers)
    groups = symbols(row["leg_group_id"] for row in all_rules)
    media = symbols(media_table)
    db.executescript(SCHEMA)
    with db:
        db.execute("INSERT INTO feed VALUES (?,?,?)", (approval, day, media["cash"]))
        db.executemany("INSERT INTO network VALUES (?)", [(network,) for network in routes.values()])
        db.executemany("INSERT INTO route VALUES (?,?)", routes.items())
        db.executemany("INSERT INTO trip VALUES (?,?)", trips.items())
        db.executemany("INSERT INTO membership VALUES (?,?)",
                       ((row["stop_id"], areas[row["area_id"]]) for row in rows(source, "stop_areas")))
        db.executemany("INSERT INTO product VALUES (?,?)", ((number, name) for name, number in products.items()))
        db.executemany("INSERT INTO leg_group VALUES (?,?)", ((number, name) for name, number in groups.items()))
        db.executemany("INSERT INTO rule VALUES (?,?,?,?,?)",
                       ((row["network_id"], areas.get(row["from_area_id"], DEFAULT_SCHEMA["unclassified_area"]),
                         areas.get(row["to_area_id"], DEFAULT_SCHEMA["unclassified_area"]),
                         products[row["fare_product_id"]], groups[row["leg_group_id"]]) for row in all_rules))
        db.executemany("INSERT INTO offer VALUES (?,?,?)",
                       ((products[offer["fare_product_id"]], media.get(offer["fare_media_id"], 0), offer["amount"])
                        for offer in offers))
        db.executemany("INSERT INTO boarding VALUES (?,?,?,?,?)", (
            (row["trip_id"], int(row["stop_sequence"]), row["stop_id"],
             int(row["pickup_type"] in ("", "0")), int(row["drop_off_type"] in ("", "0")))
            for row in rows(source, "stop_times") if row["trip_id"] in trips
        ))
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("SQLite rejected the completed catalog")
    return {name: db.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
            for name in ("trip", "boarding", "rule", "offer", "membership")}


def index(archive, approval, day, output):
    started = perf_counter()
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError("the approved day must be YYYY-MM-DD")
    compact_day = day.replace("-", "")
    with approved_archive(archive, approval) as source, TemporaryDirectory(dir=output.parent) as folder:
        candidate = Path(folder) / "prepared.sqlite"
        db = sqlite3.connect(candidate)
        try:
            count = add_feed(db, source, approval, compact_day)
        finally:
            db.close()
        with candidate.open("rb") as stream:
            database_sha = file_digest(stream, "sha256").hexdigest()
        os.link(candidate, output)
    return {"source_archive_sha256": approval, "service_day": day, "catalog_sha256": database_sha,
            "bytes": output.stat().st_size, "rows": count, "prepare_seconds": perf_counter() - started}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("approval")
    parser.add_argument("day")
    parser.add_argument("output", type=Path)
    print(json.dumps(index(**vars(parser.parse_args())), indent=2))
