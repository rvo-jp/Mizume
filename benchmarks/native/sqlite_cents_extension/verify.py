"""Grade the same SQLite shell and SQL with independently read Parquet expectations."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from subprocess import CalledProcessError, run
from tempfile import NamedTemporaryFile, TemporaryDirectory

import duckdb
import pyarrow.parquet as parquet

from benchmarks.native.parquet_cents.numeric import cents_from_float
from benchmarks.native.parquet_cents.verify import expected, sha
from benchmarks.native.parquet_cents.verify_monthly import MONTHS


AUDIT = """
SELECT zone AS location_id, count(*) AS trips, count(amount) AS known_totals,
       coalesce(sum(audit_cents(amount)), 0) AS total_cents
FROM trips
GROUP BY zone
ORDER BY zone IS NULL, zone;
"""
AD_HOC = """
SELECT count(*) AS refunds, sum(audit_cents(amount)) AS cents FROM trips
WHERE zone IN (132, 138) AND amount < 0;
"""


def sqlite(shell, extension, database, sql):
    command = f".load {json.dumps(str(extension), ensure_ascii=False)} sqlite3_auditcents_init"
    return run([shell, "-batch", "-bail", "-readonly", "-list", "-header", "-separator", ",",
                "-nullvalue", "NULL", "-cmd", command, database, sql],
               capture_output=True, timeout=60)


def materialize(path, data):
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE trips (sequence INTEGER PRIMARY KEY, zone INTEGER, amount)")
        for batch in parquet.ParquetFile(data, page_checksum_verification=True).iter_batches(
            columns=["PULocationID", "total_amount"]
        ):
            db.executemany("INSERT INTO trips(zone, amount) VALUES (?, ?)",
                           zip(batch.column(0).to_pylist(), batch.column(1).to_pylist(), strict=True))


def publish(result, target):
    result.check_returncode()
    with NamedTemporaryFile(mode="wb", dir=target.parent, prefix=".audit-cents-", delete=False) as staged:
        name = Path(staged.name)
        try:
            staged.write(result.stdout)
            staged.flush()
            os.fsync(staged.fileno())
            staged.close()
            os.replace(name, target)
        finally:
            name.unlink(missing_ok=True)


def preserved(shell, extension, work, target):
    data = work / "faults.sqlite"
    if not data.exists():
        with sqlite3.connect(data) as db:
            db.execute("CREATE TABLE values_to_check(value)")
            db.executemany("INSERT INTO values_to_check SELECT ?", [(0.125,)] * 4096 + [(float("inf"),)])
            db.execute("CREATE VIEW saved_query AS SELECT audit_cents(CAST(2.675 AS REAL)) AS value")
    sample = sqlite(shell, extension, data, """
        SELECT audit_cents(CAST(2.675 AS REAL)) AS positive, audit_cents(CAST(-2.675 AS REAL)) AS negative,
               audit_cents(0.125) AS tie, audit_cents(0.015) AS near_tie, typeof(audit_cents(NULL)) AS absent;
    """)
    assert sample.returncode == 0 and sample.stdout == b"positive,negative,tie,near_tie,absent\n267,-267,12,1,null\n", sample
    failed = {
        "integer": ("SELECT audit_cents(42);", b"requires REAL or NULL"),
        "text": ("SELECT audit_cents('1.25');", b"requires REAL or NULL"),
        "blob": ("SELECT audit_cents(X'0032');", b"requires REAL or NULL"),
        "too_large": ("SELECT audit_cents(1e30);", b"nonfinite or out-of-range"),
        "sum_overflow": (
            "SELECT sum(audit_cents(column1)) FROM (VALUES (72057594037927936.0), (72057594037927936.0));",
            b"integer overflow",
        ),
        "schema_view": ("SELECT * FROM saved_query;", b"unsafe use of audit_cents"),
        "late_infinity": ("SELECT audit_cents(value) FROM values_to_check;", b"nonfinite or out-of-range"),
    }
    old = target.read_bytes()
    inode = target.stat().st_ino
    for name, (query, diagnostic) in failed.items():
        probe = sqlite(shell, extension, data, query)
        assert probe.returncode and diagnostic in probe.stderr, (name, probe)
        if name == "late_infinity":
            assert probe.stdout.count(b"12\n") == 4096, probe.stdout[-100:]
        try:
            publish(probe, target)
        except CalledProcessError:
            pass
        else:
            raise AssertionError(f"allowed failed SQL publication: {name}")
        assert target.read_bytes() == old and target.stat().st_ino == inode
        assert not list(work.glob(".audit-cents-*"))
    return list(failed)


def check(shell, mizume, cpp, data):
    checks = {}
    with TemporaryDirectory(prefix="sqlite-cents-") as scratch, duckdb.connect(config={"threads": 1}) as oracle:
        work = Path(scratch)
        target = work / "report.csv"
        for month, frozen in MONTHS.items():
            source = data / f"{month}.parquet"
            assert sha(source) == frozen, source
            expected_csv, rows, negatives, zones, cents = expected(oracle, source)
            refunds = oracle.execute("""
                SELECT total_amount FROM read_parquet(?) WHERE PULocationID IN (132, 138) AND total_amount < 0
            """, [str(source)]).fetchall()
            refunded_cents = sum(cents_from_float(amount) for amount, in refunds)
            expected_refunds = f"refunds,cents\n{len(refunds)},{refunded_cents}\n".encode()
            db = work / "trips.sqlite"
            materialize(db, source)
            for extension in (mizume, cpp):
                result = sqlite(shell, extension, db, AUDIT)
                assert result.returncode == 0 and not result.stderr, result.stderr
                publish(result, target)
                assert target.read_bytes() == expected_csv, (month, extension)
                subset = sqlite(shell, extension, db, AD_HOC)
                assert subset.returncode == 0 and subset.stdout == expected_refunds, subset
            db.unlink()
            checks[month] = dict(input_sha256=frozen, report_sha256=sha256(expected_csv).hexdigest(),
                                 rows=rows, negatives=negatives, groups=zones, cents=cents,
                                 filtered_refunds=dict(rows=len(refunds), cents=refunded_cents))
        refusals = {mode: preserved(shell, ext, work, target) for mode, ext in (("mizume", mizume), ("cpp", cpp))}
    return dict(months=checks, preservation=refusals)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ("shell", "mizume", "cpp", "data"):
        parser.add_argument(argument, type=lambda name: Path(name).resolve())
    print(json.dumps(check(**vars(parser.parse_args())), indent=2))
