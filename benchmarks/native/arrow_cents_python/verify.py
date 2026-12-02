"""Check owner callbacks and real numeric reports through the installed extension."""
import argparse
import ctypes as c
import json
from pathlib import Path
import signal
import shlex
from subprocess import run
import sys
from tempfile import TemporaryDirectory

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from _mizume_arrow_cents import aggregate, aggregate_batches
from benchmarks.native.parquet_cents.construction import MAX_BATCH, state_for
from benchmarks.native.parquet_cents.monthly import publish
from benchmarks.native.parquet_cents.verify import expected, sha
from benchmarks.native.parquet_cents.verify_monthly import MONTHS


class Array(c.Structure):
    _fields_ = [(name, c.c_int64) for name in ("length", "null_count", "offset", "n_buffers", "n_children")]
    _fields_ += [(name, c.c_void_p) for name in ("buffers", "children", "dictionary", "release", "private_data")]


class Schema(c.Structure):
    _fields_ = [(name, c.c_void_p) for name in ("format", "name", "metadata")]
    _fields_ += [(name, c.c_int64) for name in ("flags", "n_children")]
    _fields_ += [(name, c.c_void_p) for name in ("children", "dictionary", "release", "private_data")]


pointer = c.pythonapi.PyCapsule_GetPointer
pointer.argtypes = (c.py_object, c.c_char_p)
pointer.restype = c.c_void_p


class Tracked:
    def __init__(self, array):
        self.capsules = array.__arrow_c_array__()
        self.released = [0, 0]
        self.callbacks = []
        self.schema = Schema.from_address(pointer(self.capsules[0], b"arrow_schema"))
        self.array = Array.from_address(pointer(self.capsules[1], b"arrow_array"))
        for slot, descriptor in enumerate((self.schema, self.array)):
            self.track(slot, descriptor)

    def track(self, slot, descriptor):
        callback = c.CFUNCTYPE(None, c.c_void_p)
        original = callback(descriptor.release)

        released = self.released

        @callback
        def release(moved):
            released[slot] += 1
            original(moved)

        self.callbacks.append(release)
        descriptor.release = c.cast(release, c.c_void_p).value

    def __arrow_c_array__(self):
        return self.capsules

    def __del__(self):
        # Give the capsule destructors their callback references before dropping them.
        self.capsules = None


def tracked_columns(zones=(1, 2), amounts=(2.675, -0.375)):
    return Tracked(pa.array(zones, type=pa.int32())), Tracked(pa.array(amounts, type=pa.float64()))


def rejects(error, source, owners, operation=aggregate):
    try:
        operation(source)
    except error:
        pass
    else:
        raise AssertionError(f"expected {error.__name__}")
    assert all(owner.released == [1, 1] for owner in owners)


def ownership():
    completed = []
    zones = Tracked(pa.array([None] * 9 + [1, None, 2, None], type=pa.int32()).slice(9))
    amounts = Tracked(pa.array([None] * 13 + [2.675, -2.675, None, 0.125], type=pa.float64()).slice(13))
    assert aggregate([(zones, amounts)]) == state_for({0: (2, 2, -255), 1: (1, 1, 267), 2: (1, 0, 0)})
    assert zones.released == amounts.released == [1, 1]
    completed.append("independent_nullable_bit_windows_and_release")
    rejects(ValueError, [(zones, amounts)], [zones, amounts])
    completed.append("repeated_capsule")

    class FailedExport:
        def __arrow_c_array__(self):
            raise RuntimeError("second column interrupted")

    zones = Tracked(pa.array([1], type=pa.int32()))
    rejects(RuntimeError, [(zones, FailedExport())], [zones])
    completed.append("second_column_export_failure")

    cases = (
        ("wrong_schema", TypeError, Tracked(pa.array(["1", "2"])), Tracked(pa.array([1.25, 2.5], type=pa.float64()))),
        ("different_row_count", ValueError, *tracked_columns(amounts=(2.675,))),
        ("late_nonfinite", ValueError, *tracked_columns(amounts=(2.675, float("inf")))),
        ("late_invalid_zone", ValueError, *tracked_columns(zones=(1, 266))),
        ("empty", None, *tracked_columns(zones=(), amounts=())),
        ("range_overflow", ValueError, *tracked_columns()),
        ("oversized_batch", ValueError, *tracked_columns([1] * (MAX_BATCH + 1), [0.0] * (MAX_BATCH + 1))),
    )
    for name, error, zones, amounts in cases:
        if name == "range_overflow":
            zones.array.offset = (1 << 63) - 1
        if error is None:
            assert aggregate([(zones, amounts)]) == state_for({})
            assert zones.released == amounts.released == [1, 1]
        else:
            rejects(error, [(zones, amounts)], [zones, amounts])
        completed.append(name)

    for name, error in (("iterator_failure", RuntimeError), ("early_interrupt", KeyboardInterrupt)):
        columns = tracked_columns()

        def stopped():
            yield columns
            assert all(owner.released == [1, 1] for owner in columns)
            if error is KeyboardInterrupt:
                signal.raise_signal(signal.SIGINT)
            raise RuntimeError("producer stopped")

        rejects(error, stopped(), columns)
        completed.append(name)
    assert aggregate(iter(())) == state_for({})
    return completed


def named_ownership():
    zones = pa.array([None] * 9 + [1, None, 2, None], type=pa.int32()).slice(9)
    amounts = pa.array([None] * 13 + [2.675, -2.675, None, 0.125], type=pa.float64()).slice(13)
    names = ["total_amount", "other", "PULocationID"]
    columns = [amounts, pa.array(["ignored"] * 4), zones]

    valid = Tracked(pa.record_batch(columns, names=names))
    expected = state_for({0: (2, 2, -255), 1: (1, 1, 267), 2: (1, 0, 0)})
    assert aggregate_batches([valid]) == expected and valid.released == [1, 1]
    assert aggregate_batches([]) == state_for({})
    rejects(ValueError, [valid], [valid], aggregate_batches)
    complete = ["name_order_and_independent_offsets", "empty", "repeated_export"]

    def batch(fields, values=columns):
        return Tracked(pa.record_batch(values, names=fields))

    bad_parent = Tracked(pa.StructArray.from_arrays(columns, names=names,
                                                   mask=pa.array([True, False, False, False])))
    wrong_type = batch(names, [amounts, columns[1], pa.array([1] * 4, type=pa.int64())])
    for label, kind, invalid in (
        ("duplicate_field", ValueError, batch(["total_amount", "PULocationID", "PULocationID"])),
        ("missing_field", ValueError, batch(["total_amount", "other", "zone"])),
        ("wrong_field_type", TypeError, wrong_type),
        ("nullable_parent", ValueError, bad_parent),
    ):
        accepted = batch(names)
        rejects(kind, [accepted, invalid], [accepted, invalid], aggregate_batches)
        complete.append(label)
    return complete


def check(data):
    observed = {"ownership": ownership(), "named_ownership": named_ownership(), "months": {}}
    with TemporaryDirectory(prefix="arrow-cents-independent-") as raw, duckdb.connect(config={"threads": 1}) as oracle:
        root = Path(raw)
        launcher = root / "projector"
        launcher.write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} "
                            '-m benchmarks.native.arrow_cents_python.driver "$@"\n')
        launcher.chmod(0o700)
        output = root / "monthly.json"
        for month, approved in MONTHS.items():
            source = data / f"{month}.parquet"
            assert sha(source) == approved
            csv, rows, negatives, _, _ = expected(oracle, source)
            publish(launcher, source, output, month, approved)
            receipt = json.loads(output.read_bytes())
            assert receipt["input_sha256"] == approved and receipt["csv"].encode("ascii") == csv
            observed["months"][month] = {"rows": rows, "negative": negatives, "report_sha256": receipt["csv_sha256"]}
        reordered = root / "reordered.parquet"
        pq.write_table(pa.table({"total_amount": pa.array([-0.375], type=pa.float64()),
                                 "PULocationID": pa.array([1], type=pa.int32())}), reordered)
        reordered_report = run([launcher, reordered], capture_output=True, check=True, timeout=30)
        assert reordered_report.stdout.endswith(b"1,1,1,-38\n")
        described = root / "ordinary-metadata.parquet"
        schema = pa.schema([pa.field("PULocationID", pa.int32(), metadata={b"note": b"zone"}),
                            pa.field("total_amount", pa.float64())], metadata={b"note": b"file"})
        pq.write_table(pa.Table.from_arrays([pa.array([1], type=pa.int32()), pa.array([1.25])],
                                           schema=schema), described)
        described_report = run([launcher, described], capture_output=True, check=True, timeout=30)
        assert described_report.stdout.endswith(b"1,1,1,125\n")
        invalid_empty = root / "wrong-empty-schema.parquet"
        pq.write_table(pa.table({"total_amount": pa.array([], type=pa.float64()),
                                 "PULocationID": pa.array([], type=pa.int64())}), invalid_empty)
        wrong_type = run([launcher, invalid_empty], capture_output=True, timeout=30)
        assert wrong_type.returncode and not wrong_type.stdout and b"PULocationID" in wrong_type.stderr
        observed["named_columns_and_empty_schema"] = True
        observed["ordinary_parquet_metadata"] = True

        before = output.read_bytes()
        damaged = root / "late-invalid.parquet"
        rows = min(MAX_BATCH, 65536)
        pq.write_table(pa.table({"PULocationID": pa.array([1] * (rows + 1), type=pa.int32()),
                                 "total_amount": pa.array([2.675] * rows + [float("inf")], type=pa.float64())}),
                       damaged, row_group_size=rows)
        with pq.ParquetFile(damaged) as file:
            assert [batch.num_rows for batch in file.iter_batches(batch_size=rows)] == [rows, 1]
        result = run([sys.executable, "-m", "benchmarks.native.parquet_cents.monthly", launcher,
                      damaged, output, "2025-01", sha(damaged)], capture_output=True, timeout=30)
        assert result.returncode and b"Mizume declined" in result.stderr
        assert not result.stdout and output.read_bytes() == before
        assert not list(root.glob(".tlc-monthly-*"))
        observed["late_failure_preserved_report"] = True
    return observed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    print(json.dumps(check(parser.parse_args().data), indent=2))
