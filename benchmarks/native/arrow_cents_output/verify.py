"""Compare directly imported Arrow results with the existing and independent consumers."""

from argparse import ArgumentParser
from csv import DictReader
from hashlib import file_digest, sha256
from io import StringIO
import json
from pathlib import Path

import duckdb
import pyarrow as pa
from pyarrow.cffi import ffi
from pyarrow.parquet import ParquetFile

from mizume_arrow_cents import MAX_BATCH
from mizume_arrow_cents._mizume_arrow_cents import aggregate_batches as aggregate_state
from benchmarks.native.parquet_cents.construction import STATE_BYTES, state_for
from benchmarks.native.parquet_cents.report import HEADER, totals
from benchmarks.native.parquet_cents.verify import expected
from benchmarks.native.arrow_cents_output.project import DECIMAL_LIMIT

ffi.cdef("""
int mizume_cents_arrow_batch(const uint8_t *, size_t, struct ArrowSchema *, struct ArrowArray *);
""")

MONTHS = {
    "2024-12": (3668371, "41ebf7db80bebde60c58e5143c14cdf38ad04a0f3e3ff44215b3e240d55f6c78"),
    "2025-01": (3475226, "9af277e4c0d3f9deb30644da822981e1e7df6af58313170fd3aa8a474485488a"),
}
SCHEMA = pa.schema([
    pa.field("location_id", pa.int32()),
    pa.field("trips", pa.uint64(), nullable=False),
    pa.field("known_totals", pa.uint64(), nullable=False),
    pa.field("total_cents", pa.decimal128(38, 0), nullable=False),
])


def native_batch(api, state):
    schema = ffi.new("struct ArrowSchema*")
    array = ffi.new("struct ArrowArray*")
    payload = ffi.from_buffer("const uint8_t[]", state)
    error = api.mizume_cents_arrow_batch(payload, len(state), schema, array)
    if error:
        assert array.release == ffi.NULL and schema.release == ffi.NULL
        raise ValueError("compiled projection rejected the aggregate")
    try:
        result = pa.RecordBatch._import_from_c(int(ffi.cast("uintptr_t", array)),
                                              int(ffi.cast("uintptr_t", schema)))
        assert array.release == ffi.NULL and schema.release == ffi.NULL
        return result
    finally:
        if array.release != ffi.NULL:
            array.release(array)
        if schema.release != ffi.NULL:
            schema.release(schema)


def python_batch(state):
    names = SCHEMA.names
    records = [dict(zip(names, row, strict=True)) for row in totals(state)]
    return pa.RecordBatch.from_pylist(records, schema=SCHEMA)


def independent(decoder, batch, wanted):
    batch.validate(full=True)
    assert batch.schema == SCHEMA
    decoder.register("native_zones", pa.Table.from_batches([batch]))
    try:
        consumed = decoder.execute("""
            SELECT location_id, trips, known_totals, total_cents FROM native_zones
            ORDER BY location_id NULLS LAST
        """).fetchall()
    finally:
        decoder.unregister("native_zones")
    observed = [tuple(row[name] for name in SCHEMA.names) for row in batch.to_pylist()]
    assert observed == list(wanted)
    assert consumed == list(wanted)


def rows_from_csv(data):
    return [
        (None if row["location_id"] == "NULL" else int(row["location_id"]),
         int(row["trips"]), int(row["known_totals"]), int(row["total_cents"]))
        for row in DictReader(StringIO(data.decode("ascii")))
    ]


def check_months(api, decoder, folder, states):
    observed = {}
    live = []
    for month, (row_count, approved) in MONTHS.items():
        source = folder / f"{month}.parquet"
        with source.open("rb") as data:
            assert file_digest(data, "sha256").hexdigest() == approved
        with ParquetFile(source, page_checksum_verification=True) as file:
            state = bytearray(aggregate_state(file.iter_batches(batch_size=MAX_BATCH)))
        if states:
            (states / f"{month}.state").write_bytes(state)
        oracle, rows, negative, zones, all_cents = expected(decoder, source)
        assert rows == row_count
        baseline = python_batch(state)
        produced = native_batch(api, state)
        state[:] = bytes([255]) * len(state)
        live.append((baseline, produced, rows_from_csv(oracle)))
        observed[month] = dict(source_sha256=approved, rows=rows, negative_rows=negative,
                               zones=zones, exact_total_cents=all_cents,
                               independent_csv_sha256=sha256(oracle).hexdigest())
    while live:
        baseline, produced, target = live.pop()
        assert produced.equals(baseline)
        independent(decoder, produced, target)
    return observed


def check_boundaries(api, decoder):
    empty = native_batch(api, bytes(STATE_BYTES))
    independent(decoder, empty, [])
    largest, smallest = DECIMAL_LIMIT - 1, -DECIMAL_LIMIT + 1
    amounts = {0: (5, 0, 0), 1: (2, 1, largest), 265: (3, 2, smallest)}
    state = state_for(amounts)
    boundary = native_batch(api, state)
    independent(decoder, boundary, [(1, 2, 1, largest), (265, 3, 2, smallest), (None, 5, 0, 0)])
    refused = (state[:-1],
               state_for({1: (1, 1, DECIMAL_LIMIT)}),
               state_for({1: (1, 1, -DECIMAL_LIMIT)}),
               state_for({1: (1, 2, 0)}),
               state_for({1: (1, 0, 1)}),
               state_for({1: (1 << 63, 0, 0)}))
    for malformed in refused:
        try:
            native_batch(api, malformed)
        except ValueError:
            pass
        else:
            raise AssertionError("published an invalid byte layout or amount")
    return dict(empty_preserves_schema=True, null_location_last=True, native_precision_decimals=38,
                independently_imported_decimal_limits=[smallest, largest], rejected_inputs=len(refused))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("library", type=Path)
    parser.add_argument("input_dir", type=Path)
    parser.add_argument("--state-dir", type=Path)
    args = parser.parse_args()
    if args.state_dir:
        args.state_dir.mkdir(exist_ok=False)
    api = ffi.dlopen(str(args.library.resolve()))
    with duckdb.connect(config={"threads": 1}) as decoder:
        data = check_months(api, decoder, args.input_dir, args.state_dir)
        boundaries = check_boundaries(api, decoder)
    print(json.dumps({"months":data, "boundaries":boundaries,
                      "decoder":f"DuckDB {duckdb.__version__}, PyArrow {pa.__version__}"},
                     indent=2))


if __name__ == "__main__":
    main()
