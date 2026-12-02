"""Use the native fare kernel with a leg from a fixed MBTA archive."""
import argparse
import ctypes
from dataclasses import asdict
import json
from pathlib import Path

from .source import Leg, prepare
from .wire import DEFAULT_SCHEMA, pack, read_schema, row_struct, symbol, unpack


def symbols(values):
    return {value: number for number, value in enumerate(sorted(set(values) - {""}), start=1)}


def encode(inputs, schema=DEFAULT_SCHEMA):
    areas = symbols([area for values in inputs.memberships.values() for area in values] + [
        row[key] for row in inputs.rules for key in ("from_area_id", "to_area_id")
    ])
    if len(areas) > schema["highest_area_bit"]:
        raise ValueError("the area set exceeds the compact profile")
    products = symbols(row["fare_product_id"] for row in inputs.products)
    groups = symbols(row["leg_group_id"] for row in inputs.rules)
    media = symbols(inputs.media)

    def mask(stop):
        return sum(1 << areas[area] for area in inputs.memberships[stop])

    unclassified = schema["unclassified_area"]
    rule_rows = b"".join(pack(schema, "Rule", from_area=areas.get(row["from_area_id"], unclassified),
                              to_area=areas.get(row["to_area_id"], unclassified), fare_product=products[row["fare_product_id"]],
                              leg_group=groups[row["leg_group_id"]]) for row in inputs.rules)
    offer_rows = bytearray()
    amounts = bytearray()
    for offer in inputs.products:
        amount = offer["amount"].encode("ascii")
        offer_rows.extend(pack(schema, "Offer", offer_product=products[offer["fare_product_id"]],
                               offer_media=media.get(offer["fare_media_id"], 0), amount_start=len(amounts),
                               amount_length=len(amount)))
        amounts.extend(amount)
    transport = (rule_rows, bytes(offer_rows), bytes(amounts))
    requested = mask(inputs.leg.origin), mask(inputs.leg.destination), media["cash"]
    return transport, requested, products, groups


def quote(binary, inputs, schema=DEFAULT_SCHEMA):
    try:
        function = getattr(ctypes.CDLL(str(binary)), symbol(schema))
    except AttributeError as error:
        raise ValueError("library does not match the expected fare wire declaration") from error
    return call_quote(function, inputs, schema)


def call_quote(function, inputs, schema):
    transport, requested, products, groups = encode(inputs, schema)
    span = (ctypes.c_void_p, ctypes.c_size_t)
    function.argtypes = [*span * 3, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t, *span]
    function.restype = ctypes.c_int32
    width = row_struct(schema, "Quote").size
    old = b"\x98" * width
    output = ctypes.create_string_buffer(old, width)
    args = [item for part in transport for item in (part, len(part))]
    code = function(*args, *requested, output, width)
    if code:
        assert output.raw == old, "a rejected quote rewrote the output"
        raise ValueError(f"the native fare selector declined with status {code}")
    result = unpack(schema, "Quote", output.raw)
    product, = (key for key, value in products.items() if value == result["product"])
    group, = (key for key, value in groups.items() if value == result["leg_group"])
    return {"product": product, "leg_group": group, "media": "cash", "currency": "USD", "cents": result["cents"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("library", type=lambda name: Path(name).resolve())
    parser.add_argument("archive", type=lambda name: Path(name).resolve())
    parser.add_argument("sha256")
    for name in ("route", "trip", "origin", "destination", "day"):
        parser.add_argument(name)
    parser.add_argument("--wire", type=Path)
    args = parser.parse_args()
    leg = Leg(**{field: getattr(args, field) for field in Leg.__dataclass_fields__})
    data = prepare(args.archive, args.sha256, leg)
    schema = read_schema(args.wire) if args.wire else DEFAULT_SCHEMA
    result = quote(args.library, data, schema)
    print(json.dumps({"leg": asdict(leg), "stop_sequence": data.stop_order, "fare": result}, indent=2))


if __name__ == "__main__":
    main()
