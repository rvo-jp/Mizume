"""Check Arrow C Stream ownership and output against a native Mizume consumer."""

from argparse import ArgumentParser
import ctypes as c
from hashlib import sha256
from itertools import islice
import json
from pathlib import Path
from struct import unpack

import pyarrow as pa
import pyarrow.parquet as pq

PIN = "9af277e4c0d3f9deb30644da822981e1e7df6af58313170fd3aa8a474485488a"
COLUMN = "PULocationID"
ROWS = 4096
SCHEMA = pa.schema([(COLUMN, pa.int32())])
INITIAL = b"\xb5" * 16


class Source(c.Structure):
    _fields_ = [(name, c.c_void_p) for name in
                ("get_schema", "get_next", "get_last_error", "release", "private_data")]


class Probe(c.Structure):
    _fields_ = [
        ("stream", c.POINTER(Source)),
        ("events", c.c_uint32 * 16),
        ("event_count", c.c_size_t),
        ("next_batch", c.c_uint32),
        ("stream_closed", c.c_bool),
    ]


def capture_source(iterator, schema):
    reader = pa.RecordBatchReader.from_batches(schema, iterator)
    capsule = reader.__arrow_c_stream__()
    find_pointer = c.pythonapi.PyCapsule_GetPointer
    find_pointer.argtypes = (c.py_object, c.c_char_p)
    find_pointer.restype = c.c_void_p
    address = find_pointer(capsule, b"arrow_array_stream")
    assert address
    return capsule, c.cast(address, c.POINTER(Source))


def fingerprint(values):
    state = 2166136261
    for value in values:
        state = ((state ^ int(value is not None)) * 16777619) & 0xFFFFFFFF
        if value is None:
            value = 0
        state = ((state ^ (value & 0xFFFFFFFF)) * 16777619) & 0xFFFFFFFF
    return state


def run(consumer, make_batches, *, schema=SCHEMA, expected_values=None, status=0,
        events, short=False):
    released_frames = []

    def iterator():
        try:
            yield from make_batches()
        finally:
            released_frames.append("reader_iterator")

    # The capsule now owns the only Reader reference in the caller.
    capsule, stream = capture_source(iterator(), schema)
    probe = Probe(stream=stream)
    pointer = c.cast(c.pointer(probe), c.c_void_p)
    old = INITIAL[:3] if short else INITIAL
    report = (c.c_uint8 * len(old)).from_buffer_copy(old)
    result = consumer(c.byref(pointer), c.sizeof(pointer), c.byref(report), c.sizeof(report))
    observed = list(probe.events[:probe.event_count])
    assert result == status, (result, observed)
    assert observed == list(events), (observed, events)
    assert bool(stream.contents.release) == short
    assert probe.stream_closed == (not short)
    if expected_values is not None:
        assert released_frames == ["reader_iterator"]
    output = bytes(report)
    if expected_values is not None:
        counts_and_hashes = tuple(item for values in expected_values for item in (len(values), fingerprint(values)))
        assert unpack("<IIII", output) == counts_and_hashes, (output.hex(), counts_and_hashes)
    else:
        assert output == old, output
    del capsule
    return dict(status=result, report_hex=output.hex(), events=observed, iterator_finalized=bool(released_frames))


def real_rows(path, count=None):
    with pq.ParquetFile(path) as source:
        batches = source.iter_batches(batch_size=ROWS, columns=[COLUMN])
        if count is not None:
            batches = islice(batches, count)
        yield from batches


def verify(library, source, *, independent_parquet=False, early_release=False):
    assert sha256(source.read_bytes()).hexdigest() == PIN
    image = c.CDLL(str(library))
    consumer = image.analyze_arrow_pair
    consumer.argtypes = (c.c_void_p, c.c_size_t, c.c_void_p, c.c_size_t)
    consumer.restype = c.c_int32
    values = tuple(batch.column(0).to_pylist() for batch in real_rows(source, 2))
    if independent_parquet:
        import duckdb
        with duckdb.connect() as connection:
            rows = connection.execute(f"SELECT {COLUMN} FROM read_parquet(?) LIMIT {ROWS*2}", [str(source)]).fetchall()
        assert [i for part in values for i in part] == [row[0] for row in rows]

    def sliced():
        yield next(real_rows(source, 1)).slice(19, 257)
        column = pa.array([None if i % 13 == 0 else n for i,n in enumerate(values[1])], type=pa.int32())
        yield pa.record_batch([column.slice(23, 1024)], schema=SCHEMA)

    def fail(second):
        if second:
            yield next(real_rows(source, 1))
        raise OSError("controlled read failure")

    def empty_then_data():
        yield next(real_rows(source, 1)).slice(7, 0)
        yield next(real_rows(source, 1)).slice(7, 5)

    events = (1,2,11,12,3,4,21,22,32,31) if early_release else (1,2,11,12,3,21,22,32,31,4)
    outcomes = dict(
        real_two=run(consumer, lambda: real_rows(source), expected_values=values, events=events),
        offsets_and_nulls=run(consumer, sliced, expected_values=(
            values[0][19:276],
            [None if index % 13==0 else values[1][index] for index in range(23,1047)],
        ), events=events),
        empty_batch=run(consumer, empty_then_data, expected_values=([], values[0][7:12]), events=events),
        end_before_first=run(consumer, lambda: iter(()), status=67, events=(1,2,51,3,4)),
        end_after_first=run(consumer, lambda: real_rows(source,1), status=67, events=(1,2,11,52,31,3,4)),
        get_next_failed=run(consumer, lambda: fail(False), status=74, events=(1,2,61,3,4)),
        second_get_next_failed=run(consumer, lambda: fail(True), status=74, events=(1,2,11,62,31,3,4)),
        different_schema=run(consumer, lambda: iter(()), schema=pa.schema([(COLUMN,pa.int64())]),
                             status=65, events=(1,2,3,4)),
        short_report=run(consumer, lambda: real_rows(source), status=64, short=True, events=()),
    )
    return dict(source_sha256=PIN, producer=pa.__version__, independent_parquet=independent_parquet,
                library_sha256=sha256(library.read_bytes()).hexdigest(), results=outcomes)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("library", type=lambda value: Path(value).resolve())
    parser.add_argument("nyc_tlc", type=lambda value: Path(value).resolve())
    parser.add_argument("--independent-parquet", action="store_true")
    parser.add_argument("--early-release", action="store_true")
    args = parser.parse_args()
    print(json.dumps(verify(args.library,args.nyc_tlc,independent_parquet=args.independent_parquet,
                            early_release=args.early_release),indent=2))
