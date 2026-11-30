"""Compare unordered GTFS rows using independent CSV decoding and SQLite keys."""

from argparse import ArgumentParser
from contextlib import closing
import csv
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

from .stop_time_diff import observations


def load(connection, name, path):
    connection.execute(f"""
        CREATE TABLE {name} (
            trip TEXT NOT NULL, seq INTEGER NOT NULL, stop TEXT NOT NULL,
            arrival INTEGER, departure INTEGER, PRIMARY KEY (trip, seq)
        ) WITHOUT ROWID
    """)
    source_record = 1

    def rows():
        nonlocal source_record
        for source_record, (key, values) in enumerate(observations(path, ordered=False), 2):
            yield (*key, *values)

    try:
        connection.executemany(f"INSERT INTO {name} VALUES (?, ?, ?, ?, ?)", rows())
    except sqlite3.IntegrityError as error:
        raise ValueError(f"duplicate_stop_key in {name} at original record {source_record}") from error
    return source_record - 1


def compare(before, after, work):
    database = work / "stops.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        # These tables are private scratch. Failed or interrupted work is discarded.
        connection.execute("PRAGMA journal_mode=OFF")
        connection.execute("PRAGMA synchronous=OFF")
        connection.execute("PRAGMA cache_size=-65536")
        with connection:
            left = load(connection, "before", before)
            right = load(connection, "after", after)
        matched, left_only = connection.execute("""
            SELECT
                count(*) FILTER (WHERE b.trip IS NOT NULL
                    AND a.stop IS b.stop AND a.arrival IS b.arrival AND a.departure IS b.departure),
                count(*) FILTER (WHERE b.trip IS NULL)
            FROM before a LEFT JOIN after b ON (a.trip, a.seq) = (b.trip, b.seq)
        """).fetchone()
    return dict(matched=matched, changed=left - left_only - matched,
                left_only=left_only, right_only=right - left + left_only)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("--scratch", type=Path)
    args = parser.parse_args()
    csv.field_size_limit(1 << 20)
    try:
        with TemporaryDirectory(prefix="sqlite-stop-times-", dir=args.scratch) as directory:
            result = compare(args.before, args.after, Path(directory))
    except (OSError, ValueError, sqlite3.Error) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps(result, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
