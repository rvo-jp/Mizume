"""Prepare immutable catalog inputs and an independent expectation from MBTA CSV."""

from argparse import ArgumentParser
from contextlib import closing
from hashlib import sha256
import json
import sqlite3
from pathlib import Path
from statistics import median
from time import perf_counter_ns

from benchmarks.files.gtfs_calendar.catalog_rollover import catalog

from .build import MAX_BYTES, MAX_KEY_BYTES, MAX_KEYS, encode


OLD_SHA256 = "0080c5e7b934984d11c077e80a7f9e4fd1e69fa26436de70ac9051b3897b94a8"
NEW_SHA256 = "10b653ec53ade63049ec8606451edc4a864c2216a8e3f76fc5c59d907909faf2"


def make_image(names, p):
    times = []
    for _ in range(7):
        start = perf_counter_ns()
        entries = sorted((key.encode(), name.encode()) for key, name in names.items())
        if len(entries) > MAX_KEYS or any(not 0 < len(key) <= MAX_KEY_BYTES for key, _ in entries):
            raise ValueError("input exceeds the image key limits")
        image = encode(entries)
        if len(image) > MAX_BYTES:
            raise ValueError("input exceeds the image byte limit")
        times.append(perf_counter_ns() - start)
    p.write_bytes(image)
    return dict(rows=len(names), bytes=len(image), sha256=sha256(image).hexdigest(),
                encoding_median_ns=int(median(times)))


def make_sqlite(names, path):
    if path.exists():
        raise FileExistsError(path)
    start = perf_counter_ns()
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE stops(id BLOB PRIMARY KEY, name BLOB NOT NULL) WITHOUT ROWID")
        db.executemany("INSERT INTO stops VALUES (?,?)",
                       sorted((key.encode(), name.encode()) for key, name in names.items()))
    elapsed = perf_counter_ns() - start
    with closing(sqlite3.connect(path.as_uri() + "?immutable=1", uri=True)) as db:
        start = perf_counter_ns()
        checks = db.execute("PRAGMA integrity_check").fetchall()
        assert checks == [("ok",)], checks
        check_ns = perf_counter_ns() - start
    return dict(bytes=path.stat().st_size, sha256=sha256(path.read_bytes()).hexdigest(),
                build_ns=elapsed, integrity_check_ns=check_ns)


def prepare(old_archive, next_archive, output, sqlite=False):
    old, old_csv = catalog(old_archive, OLD_SHA256, output / "old-stops.txt")
    next_, next_csv = catalog(next_archive, NEW_SHA256, output / "next-stops.txt")
    missing = "!absent!"
    if missing in old or missing in next_:
        raise ValueError("absent control collides with a real key")

    def name_bytes(names, key):
        return names[key].encode().hex() if key in names else "-"

    keys = old.keys() | next_.keys() | {missing}
    # Deterministic permutation of queries that interleaves hits and misses in both catalogs.
    order = sorted(keys, key=lambda key: sha256(key.encode()).digest())
    with (output / "expected.tsv").open("w", encoding="ascii", newline="\n") as stream:
        for key in order:
            fields = (key.encode().hex(), name_bytes(old, key), name_bytes(next_, key))
            stream.write("\t".join(fields) + "\n")

    result = dict(
        old=dict(archive_sha256=OLD_SHA256, csv_sha256=old_csv, **make_image(old, output / "old.mzc")),
        next=dict(archive_sha256=NEW_SHA256, csv_sha256=next_csv, **make_image(next_, output / "next.mzc")),
        renamed=sum(old[key] != next_[key] for key in old.keys() & next_.keys()),
        removed=len(old.keys() - next_.keys()), added=len(next_.keys() - old.keys()),
        queries=len(order),
    )
    if sqlite:
        result["sqlite"] = dict(version=sqlite3.sqlite_version,
                                old=make_sqlite(old, output / "old.sqlite3"),
                                next=make_sqlite(next_, output / "next.sqlite3"))
    return result


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("old_archive", type=Path)
    parser.add_argument("next_archive", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--sqlite", action="store_true")
    args = parser.parse_args()
    print(json.dumps(prepare(args.old_archive, args.next_archive, args.output.resolve(), args.sqlite), indent=2))
