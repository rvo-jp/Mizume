"""Compare the native fare decision with SQLite over the raw rows of two MBTA feeds."""
import argparse
import csv
from dataclasses import asdict, replace
from decimal import Decimal
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import sqlite3

from .quote import quote
from .source import Leg, approved_archive, prepare
from .wire import DEFAULT_SCHEMA, read_schema


FEEDS = {
    "20250521": ("0080c5e7b934984d11c077e80a7f9e4fd1e69fa26436de70ac9051b3897b94a8", (
        Leg("Boat-F4", "Boat-F4-0630-Long-B-01-Weekday-Summer-25", "Boat-Long-South", "Boat-Charlestown", "2025-05-21"),
        Leg("CR-Fitchburg", "SPRING2025V2-728490-431", "BNT-0000", "FR-0494-CS", "2025-05-21"),
    ), (370, 1225)),
    "20261120": ("10b653ec53ade63049ec8606451edc4a864c2216a8e3f76fc5c59d907909faf2", (
        Leg("Boat-F4", "Boat-F4-0630-Long-F4-A-Weekday-Fall-26", "Boat-Long-South", "Boat-Charlestown", "2026-11-20"),
        Leg("CR-Fitchburg", "NorthFall26WKDYBase-882012-4019", "BNT-0000", "FR-0494-CS", "2026-11-20"),
    ), (240, 1225)),
}

FIND = """
WITH selected AS (
    SELECT network FROM routes WHERE route_id = :route
),
origin AS (
    SELECT area FROM membership WHERE stop = :origin
),
destination AS (
    SELECT area FROM membership WHERE stop = :destination
)
SELECT DISTINCT products.id, rules.leg_group, products.amount
FROM rules
JOIN selected ON selected.network = rules.network
JOIN products ON products.id = rules.product
WHERE products.media = 'cash' AND products.currency = 'USD'
  AND rules.time_start = '' AND rules.time_end = '' AND rules.transfer_only IN ('', '0')
  AND (
       (rules.origin = '' AND rules.destination = ''
        AND NOT EXISTS (SELECT 1 FROM origin) AND NOT EXISTS (SELECT 1 FROM destination))
       OR
       (rules.origin IN (SELECT area FROM origin) AND rules.destination IN (SELECT area FROM destination))
  )
"""


def oracle(archive, approved, db):
    tables = (
        ("routes", "routes", (("route_id", "route_id"), ("network", "network_id"))),
        ("membership", "stop_areas", (("stop", "stop_id"), ("area", "area_id"))),
        ("rules", "fare_leg_rules", (("network", "network_id"), ("origin", "from_area_id"),
                                    ("destination", "to_area_id"), ("product", "fare_product_id"),
                                    ("leg_group", "leg_group_id"), ("time_start", "from_timeframe_group_id"),
                                    ("time_end", "to_timeframe_group_id"), ("transfer_only", "transfer_only"))),
        ("products", "fare_products", (("id", "fare_product_id"), ("media", "fare_media_id"),
                                       ("amount", "amount"), ("currency", "currency"))),
    )
    with approved_archive(archive, approved) as source:
        for name, filename, fields in tables:
            field_names = ",".join(sql + " TEXT" for sql, _ in fields)
            placeholders = ",".join("?" for _ in fields)
            db.execute(f"CREATE TABLE {name} ({field_names})")
            csv_rows = csv.DictReader(StringIO(source.read(filename + ".txt").decode("utf-8-sig")))
            db.executemany(f"INSERT INTO {name} VALUES ({placeholders})",
                           (tuple(row[column] for _, column in fields) for row in csv_rows))


def check_one(binary, archive, approved, db, leg, exact_cents, schema):
    inputs = prepare(archive, approved, leg)
    result = quote(binary, inputs, schema)
    expected, = db.execute(FIND, asdict(leg))
    product, group, amount = expected
    cents = Decimal(amount) * 100
    assert cents == cents.to_integral_value() == exact_cents
    assert result == {"product": product, "leg_group": group, "media": "cash",
                      "currency": "USD", "cents": exact_cents}

    def same_product_table_change(new_product, new_cents):
        matches = [i for i, rule in enumerate(inputs.rules) if rule["fare_product_id"] == result["product"]
                   and rule["leg_group_id"] == result["leg_group"]
                   and (not rule["from_area_id"] or rule["from_area_id"] in inputs.memberships[leg.origin])
                   and (not rule["to_area_id"] or rule["to_area_id"] in inputs.memberships[leg.destination])]
        match, = matches
        candidate = list(inputs.rules)
        candidate[match] = candidate[match] | {"fare_product_id": new_product}
        revised = replace(inputs, rules=tuple(candidate))
        assert revised.products == inputs.products and len(revised.rules) == len(inputs.rules)
        actual = quote(binary, revised, schema)
        assert actual["product"] == new_product and actual["cents"] == new_cents
        assert actual != result
        return {"same_number_of_rules": True, "identical_product_rows": len(revised.products),
                "actual": actual, "approved_cents": exact_cents,
                "changes_amount": actual["cents"] != exact_cents}

    if leg.route == "CR-Fitchburg":
        changed = same_product_table_change("prod_cr_zone_1", 650)
    elif leg.day == "2026-11-20":
        changed = same_product_table_change("prod_cr_zone_1a", 240)
    else:
        changed = None
    return {"leg": asdict(leg), "stop_order": inputs.stop_order, "network": inputs.network,
            "area_memberships": {stop: sorted(areas) for stop, areas in inputs.memberships.items()},
            "rules_for_network": len(inputs.rules), "fare": result, "changed_rule_control": changed}


def check(binary, archives, schema=DEFAULT_SCHEMA):
    results = {}
    for edition, (approved, legs, prices) in FEEDS.items():
        archive = archives / (edition + ".zip")
        with sqlite3.connect(":memory:") as db:
            oracle(archive, approved, db)
            observed = [check_one(binary, archive, approved, db, leg, cost, schema)
                        for leg, cost in zip(legs, prices, strict=True)]
        refusals = {}
        boat = legs[0]
        for control, pin, leg in (
            ("unapproved_bytes", "0" * 64, boat),
            ("day_outside_the_feed", approved, replace(boat, day="2020-01-01")),
            ("reverse_trip_order", approved, replace(boat, origin=boat.destination, destination=boat.origin)),
        ):
            try:
                prepare(archive, pin, leg)
            except ValueError as error:
                refusals[control] = str(error)
            else:
                raise AssertionError(f"accepted {control}")
        results[edition] = {"archive_sha256": approved, "observed": observed, "refusals": refusals}
    return {"published_library_sha256": sha256(binary.read_bytes()).hexdigest(),
            "sql_reference_version": sqlite3.sqlite_version, "feeds": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("binary", "archives"):
        parser.add_argument(key, type=lambda name: Path(name).resolve())
    parser.add_argument("--wire", type=Path)
    args = parser.parse_args()
    schema = read_schema(args.wire) if args.wire else DEFAULT_SCHEMA
    print(json.dumps(check(args.binary, args.archives, schema), indent=2))
