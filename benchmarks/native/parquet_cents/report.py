"""Interpret the existing little-endian aggregate layout for Python callers."""
from struct import iter_unpack
from typing import NamedTuple

HEADER = b"location_id,trips,known_totals,total_cents\n"


class ZoneTotal(NamedTuple):
    zone: int | None
    trips: int
    known_totals: int
    total_cents: int


def totals(state):
    slots = list(iter_unpack("<QQQQ", state))
    slots.append(slots.pop(0))
    for index, (trips, known, lo, hi) in enumerate(slots, 1):
        if trips:
            signed = (hi << 64) | lo
            if hi >> 63:
                signed -= 1 << 128
            yield ZoneTotal(None if index == len(slots) else index, trips, known, signed)


def csv_report(state):
    csv = bytearray(HEADER)
    for zone, trips, known, cents in totals(state):
        label = "NULL" if zone is None else zone
        csv.extend(f"{label},{trips},{known},{cents}\n".encode())
    return bytes(csv)
