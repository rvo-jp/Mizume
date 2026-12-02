"""Use the native fare kernel with a leg from a fixed MBTA archive."""
import argparse
import ctypes
from dataclasses import asdict
import json
from pathlib import Path
from struct import pack, unpack

from .kernel import RESULT_BYTES
from .source import Leg, prepare


def symbols(values):
    return {value: number for number, value in enumerate(sorted(set(values) - {""}), start=1)}


def encode(inputs):
    areas = symbols([area for values in inputs.memberships.values() for area in values] + [
        row[key] for row in inputs.rules for key in ("from_area_id", "to_area_id")
    ])
    if len(areas) > 63:
        raise ValueError("the area set exceeds the compact profile")
    products = symbols(row["fare_product_id"] for row in inputs.products)
    groups = symbols(row["leg_group_id"] for row in inputs.rules)
    media = symbols(inputs.media)

    def mask(stop):
        return sum(1 << areas[area] for area in inputs.memberships[stop])

    rule_rows = b"".join(pack("<4I", areas.get(row["from_area_id"], 0), areas.get(row["to_area_id"], 0),
                              products[row["fare_product_id"]], groups[row["leg_group_id"]])
                         for row in inputs.rules)
    offer_rows = bytearray()
    amounts = bytearray()
    for offer in inputs.products:
        amount = offer["amount"].encode("ascii")
        offer_rows.extend(pack("<4I", products[offer["fare_product_id"]], media.get(offer["fare_media_id"], 0),
                               len(amounts), len(amount)))
        amounts.extend(amount)
    transport = (rule_rows, bytes(offer_rows), bytes(amounts))
    requested = mask(inputs.leg.origin), mask(inputs.leg.destination), media["cash"]
    return transport, requested, products, groups


def quote(binary, inputs):
    transport, requested, products, groups = encode(inputs)
    function = ctypes.CDLL(str(binary)).quote_fare
    span = (ctypes.c_void_p, ctypes.c_size_t)
    function.argtypes = [*span * 3, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t, *span]
    function.restype = ctypes.c_int32
    old = b"\x98" * RESULT_BYTES
    output = ctypes.create_string_buffer(old, RESULT_BYTES)
    args = [item for part in transport for item in (part, len(part))]
    code = function(*args, *requested, output, RESULT_BYTES)
    if code:
        assert output.raw == old, "a rejected quote rewrote the output"
        raise ValueError(f"the native fare selector declined with status {code}")
    selected_product, selected_group, cents = unpack("<3Q", output.raw)
    product, = (key for key, value in products.items() if value == selected_product)
    group, = (key for key, value in groups.items() if value == selected_group)
    return {"product": product, "leg_group": group, "media": "cash", "currency": "USD", "cents": cents}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("library", type=lambda name: Path(name).resolve())
    parser.add_argument("archive", type=lambda name: Path(name).resolve())
    parser.add_argument("sha256")
    for name in ("route", "trip", "origin", "destination", "day"):
        parser.add_argument(name)
    args = parser.parse_args()
    leg = Leg(**{field: getattr(args, field) for field in Leg.__dataclass_fields__})
    data = prepare(args.archive, args.sha256, leg)
    result = quote(args.library, data)
    print(json.dumps({"leg": asdict(leg), "stop_sequence": data.stop_order, "fare": result}, indent=2))


if __name__ == "__main__":
    main()
