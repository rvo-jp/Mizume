"""Compare direct Parquet consultation with a prepared SQLite cache."""
import argparse
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

import duckdb
import pyarrow as arrow
import pyarrow.parquet as parquet

from benchmarks.native.parquet_cents.numeric import cents_from_float
from benchmarks.native.parquet_cents.verify import sha
from benchmarks.native.parquet_cents.verify_monthly import MONTHS

FIELDS = ("PULocationID", "total_amount", "tpep_pickup_datetime")
SQL_CACHE = "SELECT count(*), audit_sum_cents(audit_cents(amount)) FROM trips"
SQL_DIRECT = "SELECT total_amount FROM read_parquet(?)"
REFUNDS = "zone IN (132,138) AND amount < 0"
DIRECT_REFUNDS = "PULocationID IN (132,138) AND total_amount < 0"


def timed(operation):
    start = perf_counter()
    value = operation()
    return (perf_counter() - start) * 1000, value


def setup(path, data):
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE trips (zone INTEGER, amount, pickup INTEGER)")
        for batch in data.iter_batches(columns=FIELDS):
            db.executemany("INSERT INTO trips VALUES (?,?,?)", zip(
                batch.column(0).to_pylist(), batch.column(1).to_pylist(),
                batch.column(2).cast(arrow.int64()).to_pylist(), strict=True,
            ))
        db.commit()
    return path.stat().st_size


def create_indexes(db):
    db.execute("CREATE INDEX refunds_by_zone ON trips(zone,amount) WHERE amount < 0")
    db.execute("CREATE INDEX by_pickup ON trips(pickup,amount)")
    db.commit()


def workloads(month, book):
    pickup_type = book.schema_arrow.field(FIELDS[2]).type
    first = datetime.fromisoformat(f"{month}-10T12:00:00")
    last = first.replace(hour=13)
    bounds = tuple(arrow.scalar(stamp, type=pickup_type).cast(arrow.int64()).as_py()
                   for stamp in (first, last))
    return [
        ("refunds", REFUNDS, [], DIRECT_REFUNDS, []),
        ("one_hour", "pickup >= ? AND pickup < ?", bounds,
         "tpep_pickup_datetime >= ? AND tpep_pickup_datetime < ?", [first, last]),
    ]


def exercise(cache, direct, source, book, observed_month):
    output = {}
    for name, cached, c_args, uncached, d_args in workloads(observed_month, book):
        cached_query = f"{SQL_CACHE} WHERE {cached}"
        direct_query = f"{SQL_DIRECT} WHERE {uncached}"
        plan = [entry[-1] for entry in cache.execute("EXPLAIN QUERY PLAN " + cached_query, c_args)]
        def direct_result():
            records = direct.execute(direct_query, [str(source), *d_args]).fetchall()
            amounts = [cents_from_float(amount) for amount, in records if amount is not None]
            return len(records), sum(amounts) if amounts else None

        runners = {
            "indexed_sqlite": lambda: cache.execute(cached_query, c_args).fetchone(),
            "direct_duckdb_python_cents": direct_result,
        }
        expected = direct_result()
        assert runners["indexed_sqlite"]() == expected
        samples = {key: [] for key in runners}
        for repeat in range(7):
            order = list(runners) if repeat % 2 == 0 else reversed(runners)
            for treatment in order:
                elapsed, result = timed(runners[treatment])
                assert result == expected, (name, result, expected)
                samples[treatment].append(elapsed)
        output[name] = {"rows": expected[0], "cents": expected[1], "cache_plan": plan,
                        "median_ms": {key: round(median(values), 3) for key, values in samples.items()}}
    return output


def compare(extension, data):
    results = {}
    with TemporaryDirectory(prefix="sqlite-scan-cost-") as scratch, duckdb.connect(
        config={"threads": 1},
    ) as direct:
        for month, accepted in MONTHS.items():
            source = data / f"{month}.parquet"
            verified_ms, digest = timed(lambda: sha(source))
            assert digest == accepted, source
            book = parquet.ParquetFile(source, page_checksum_verification=True)
            db = Path(scratch) / f"{month}.sqlite"
            prepared_ms, db_bytes = timed(lambda: setup(db, book))
            with closing(sqlite3.connect(db)) as cache:
                indexed_ms, _ = timed(lambda: create_indexes(cache))
                cache.enable_load_extension(True)
                try:
                    cache.load_extension(str(extension), entrypoint="sqlite3_auditcents_init")
                finally:
                    cache.enable_load_extension(False)
                output = exercise(cache, direct, source, book, month)
            zones, amounts, pickups = (book.schema.names.index(name) for name in FIELDS)
            first, last = workloads(month, book)[1][-1]
            excluded_hour = excluded_refunds = projected_bytes = 0
            for number in range(book.num_row_groups):
                group = book.metadata.row_group(number)
                zone, amount, time = [group.column(column) for column in (zones, amounts, pickups)]
                projected_bytes += zone.total_compressed_size + amount.total_compressed_size
                if (zone.statistics and zone.statistics.has_min_max
                        and all(site < zone.statistics.min or site > zone.statistics.max for site in (132, 138))):
                    excluded_refunds += 1
                elif amount.statistics and amount.statistics.has_min_max and amount.statistics.min >= 0:
                    excluded_refunds += 1
                if time.statistics and time.statistics.has_min_max:
                    excluded_hour += time.statistics.max < first or time.statistics.min >= last
            results[month] = {
                "parquet_bytes": source.stat().st_size, "base_sqlite_bytes": db_bytes,
                "indexed_sqlite_bytes": db.stat().st_size,
                "ms": {"approval_sha256": round(verified_ms, 2), "prepare": round(prepared_ms, 2),
                       "create_indexes": round(indexed_ms, 2)},
                "parquet_row_groups": book.num_row_groups,
                "row_groups_excluded_by_metadata": {"refunds": excluded_refunds, "one_hour": excluded_hour},
                "refund_projected_column_bytes_from_metadata": projected_bytes,
                "queries": output,
            }
            db.unlink()
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ("extension", "data"):
        parser.add_argument(argument, type=lambda name: Path(name).resolve())
    print(json.dumps(compare(**vars(parser.parse_args())), indent=2))
