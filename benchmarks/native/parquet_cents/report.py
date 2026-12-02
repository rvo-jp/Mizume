"""Render the existing little-endian aggregate layout for Python callers."""
from struct import iter_unpack

HEADER = b"location_id,trips,known_totals,total_cents\n"


def csv_report(state):
    slots = list(iter_unpack("<QQQQ", state))
    slots.append(slots.pop(0))
    csv = bytearray(HEADER)
    for index, (trips, known, lo, hi) in enumerate(slots, 1):
        if trips:
            signed = (hi << 64) | lo
            if hi >> 63:
                signed -= 1 << 128
            zone = "NULL" if index == len(slots) else str(index)
            csv.extend(f"{zone},{trips},{known},{signed}\n".encode())
    return bytes(csv)
