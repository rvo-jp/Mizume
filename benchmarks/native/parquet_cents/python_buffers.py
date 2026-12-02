"""Keep PyArrow buffers alive across the existing synchronous native C call."""
import argparse
import ctypes
from hashlib import sha256
import json
from pathlib import Path
from struct import iter_unpack

import duckdb
import pyarrow as arrow
import pyarrow.parquet as parquet

from .construction import MAX_BATCH, STATE_BYTES, state_for
from .verify import HEADER, expected, sha
from .verify_monthly import MONTHS


def column(array, expected_type, width):
    if array.type != expected_type:
        raise ValueError(f"unexpected Arrow column {array.type}")
    validity, values = array.buffers()
    start = array.offset * width
    size = len(array) * width
    if values is None or start + size > values.size:
        raise ValueError("incomplete Arrow values")
    if validity is None or not len(array):
        return (values.address + start, size, None, 0, 0)
    first_byte, first_bit = divmod(array.offset, 8)
    needed = (first_bit + len(array) + 7) // 8
    if first_byte + needed > validity.size:
        raise ValueError("incomplete Arrow validity bitmap")
    return (values.address + start, size, validity.address + first_byte, needed, first_bit)


def native(library):
    convert = ctypes.CDLL(str(library)).parquet_total_cents_batch
    pointer, word = ctypes.c_void_p, ctypes.c_size_t
    view = [pointer, word, pointer, word, word]
    convert.argtypes = [*view, *view, word, pointer, word, pointer, word]
    convert.restype = ctypes.c_int32
    return convert


def run(source, convert):
    file = parquet.ParquetFile(source, page_checksum_verification=True)
    total = file.metadata.num_rows
    if not 0 <= total < 1 << 63:
        raise ValueError("row count outside signed64")
    old = ctypes.create_string_buffer(STATE_BYTES)
    new = ctypes.create_string_buffer(STATE_BYTES)
    observed = sliced_batches = 0
    for batch in file.iter_batches(batch_size=min(MAX_BATCH, 65536), columns=["PULocationID", "total_amount"]):
        size = batch.num_rows
        slices = (batch.slice(0, 1), batch.slice(1)) if size > 1 else (batch,)
        for batch_slice in slices:
            zones, values = batch_slice.columns
            rows = len(zones)
            result = convert(*column(zones, arrow.int32(), 4), *column(values, arrow.float64(), 8),
                             rows, old, STATE_BYTES, new, STATE_BYTES)
            if result:
                raise ValueError(f"native batch refused with code {result}")
            sliced_batches += int(zones.offset > 0 and values.offset > 0)
            observed += rows
            old, new = new, old
    if observed != total:
        raise ValueError("incomplete input")
    slots = list(iter_unpack("<QQQQ", old))
    slots.append(slots.pop(0))
    csv = bytearray(HEADER)
    for index, (trips, known, lo, hi) in enumerate(slots, 1):
        if trips:
            signed = (hi << 64) | lo
            if hi >> 63:
                signed -= 1 << 128
            zone = "NULL" if index == len(slots) else str(index)
            csv.extend(f"{zone},{trips},{known},{signed}\n".encode())
    return bytes(csv), sliced_batches




def through_capsule(array):
    capsules = array.__arrow_c_array__()

    class Offer:
        def __arrow_c_array__(self, requested_schema=None):
            return capsules

    offer = Offer()
    transferred = arrow.array(offer)
    assert transferred.equals(array) and transferred.offset == array.offset
    assert [buffer.address for buffer in transferred.buffers()] == [buffer.address for buffer in array.buffers()]
    try:
        arrow.array(offer)
    except ValueError as error:
        assert "released" in str(error), error
    else:
        raise AssertionError("the same capsule was consumed twice")
    return transferred


def check_nullable_slices(convert):
    zones = arrow.array([None] * 9 + [1, None, 2, None], type=arrow.int32()).slice(9)
    amounts = arrow.array([None] * 13 + [2.675, -2.675, None, 0.125], type=arrow.float64()).slice(13)
    old, new = (ctypes.create_string_buffer(STATE_BYTES) for _ in range(2))
    zones, amounts = through_capsule(zones), through_capsule(amounts)
    one = column(zones, arrow.int32(), 4)
    two = column(amounts, arrow.float64(), 8)
    assert one[-2:] == (1, 1) and two[-2:] == (2, 5)
    assert convert(*one, *two, 4, old, STATE_BYTES, new, STATE_BYTES) == 0
    assert new.raw == state_for({0: (2, 2, -255), 1: (1, 1, 267), 2: (1, 0, 0)})
    return [zones.offset, amounts.offset]

def check(library, data):
    convert = native(library)
    output = {"synthetic_nullable_offsets": check_nullable_slices(convert),
              "same_capsule_buffers_and_single_consumption": True, "months": {}}
    with duckdb.connect(config={"threads": 1}) as oracle:
        for month, approved in MONTHS.items():
            source = data / f"{month}.parquet"
            assert sha(source) == approved
            report, offsets = run(source, convert)
            known, rows, negatives, _, _ = expected(oracle, source)
            assert report == known and offsets > 0
            output["months"][month] = dict(rows=rows, negative=negatives, sliced_batches=offsets,
                                 sha256=sha256(report).hexdigest())
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("library", "data"):
        parser.add_argument(name, type=lambda value: Path(value).resolve())
    print(json.dumps(check(**vars(parser.parse_args())), indent=2))
