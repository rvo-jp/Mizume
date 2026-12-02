"""Compare snapshot-scoped native and SQL queries on the same approved catalogs."""
import argparse
from dataclasses import asdict, replace
from decimal import Decimal
from hashlib import file_digest
import json
from pathlib import Path
from select import select
import sqlite3
from statistics import median
from subprocess import PIPE, Popen, run
from time import perf_counter_ns

from .check import FEEDS, FIND, oracle
from .indexed import index
from .source import Leg, prepare


CONTROL = "--sqlite-control"
DISCOVER = """
SELECT a.trip, b.stop
FROM boarding a JOIN boarding b ON b.trip=a.trip
JOIN trip ON trip.id=a.trip
WHERE trip.route='CR-Fitchburg' AND a.stop='BNT-0000'
  AND b.stop LIKE 'FR-0074%' AND a.sequence<b.sequence AND a.pickup=1 AND b.dropoff=1
ORDER BY a.trip,b.sequence LIMIT 1
"""


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def request(leg):
    return f"{leg.trip}\t{leg.origin}\t{leg.destination}\n"


def timing(values):
    ordered = sorted(values)
    return {"samples": len(values), "p50_us": median(values), "p95_us": ordered[(95*len(ordered)-1)//100]}


def commands(binary, catalogs, edition, mode=None, *, approval=None, day=None):
    expected, _, _ = FEEDS[edition]
    return [binary, catalogs / f"{edition}.sqlite", approval or expected, day or edition, *([mode] if mode else [])]


def compare_queries(binary, catalogs, archives, edition):
    approval, legs, _ = FEEDS[edition]
    database = catalogs / f"{edition}.sqlite"
    recorded = json.loads((catalogs / f"{edition}.json").read_bytes())
    assert recorded["catalog_sha256"] == digest(database)
    with sqlite3.connect(database) as db:
        trip, stop = db.execute(DISCOVER).fetchone()
    new_leg = Leg("CR-Fitchburg", trip, "BNT-0000", stop, legs[-1].day)
    assert new_leg not in legs
    archive = archives / f"{edition}.zip"
    verified_leg = prepare(archive, approval, new_leg)
    assert verified_leg.stop_order[0] < verified_leg.stop_order[-1]
    queries = [*legs, new_leg]
    with sqlite3.connect(":memory:") as db:
        oracle(archive, approval, db)
        expected = []
        for query in queries:
            row, = db.execute(FIND, asdict(query))
            product, group, amount = row
            cents = Decimal(amount) * 100
            assert cents == cents.to_integral_value()
            expected.append(f"fare\t{product}\t{group}\t{int(cents)}\n")
    reverse = replace(new_leg, origin=new_leg.destination, destination=new_leg.origin)
    input_text = "".join(map(request, (*queries, reverse)))
    baseline = "".join(expected) + "error\tno_leg\n"
    calls = {name: commands(binary, catalogs, edition, mode)
             for name, mode in (("Mizume", None), ("SQLite", CONTROL))}
    env = {"PATH": ""}
    for command in calls.values():
        observed = run(command, text=True, input=input_text, capture_output=True, env=env, timeout=8)
        assert (observed.returncode, observed.stdout, observed.stderr) == (0, baseline, ""), observed
    first = {name: [] for name in calls}
    warm = {name: [] for name in calls}
    for trial in range(4):
        order = list(calls) if trial % 2 == 0 else list(reversed(calls))
        for name in order:
            launch = perf_counter_ns()
            with Popen(calls[name], stdin=PIPE, stdout=PIPE, stderr=PIPE, text=True, env=env) as child:
                try:
                    for offset in range(41):
                        choice = offset % 3
                        started = perf_counter_ns() if offset else launch
                        child.stdin.write(request(queries[choice]))
                        child.stdin.flush()
                        ready, _, _ = select([child.stdout], [], [], 5)
                        assert ready, "the indexed reader did not respond"
                        answer = child.stdout.readline()
                        elapsed = (perf_counter_ns() - started) / 1000
                        assert answer == expected[choice], answer
                        (warm if offset else first)[name].append(elapsed)
                    child.stdin.close()
                    assert child.wait(timeout=5) == 0 and not child.stderr.read()
                finally:
                    if child.poll() is None:
                        child.kill()
                        child.wait(timeout=5)
    times = {name: {"fresh_process": timing(first[name]), "warm_round_trip": timing(warm[name])}
             for name in calls}
    return {"independent_answers": [entry.rstrip("\n") for entry in expected],
            "new_leg_discovered_after_indexing": asdict(new_leg),
            "new_leg_stop_order": verified_leg.stop_order,
            "catalog": recorded, "latency": times}


def check(binary, catalogs, archives):
    results = {edition: compare_queries(binary, catalogs, archives, edition) for edition in FEEDS}
    old, new = FEEDS
    approval, (ship, _), _ = FEEDS[old]
    new_db = commands(binary, catalogs, new, approval=approval, day=old)
    wrong_date = commands(binary, catalogs, old, day=new)
    for label, command in (("another_feed", new_db), ("another_day", wrong_date)):
        outcome = run(command, input=request(ship), text=True, capture_output=True, timeout=8, env={"PATH": ""})
        assert outcome.returncode == 65 and outcome.stdout == "" and "different approved feed or day" in outcome.stderr
    # A failed rebuild is never allowed to replace an existing approved catalog.
    old_catalog = catalogs / f"{old}.sqlite"
    initial = digest(old_catalog), old_catalog.stat().st_ino
    try:
        index(archives / f"{old}.zip", approval, ship.day, old_catalog)
    except FileExistsError:
        assert (digest(old_catalog), old_catalog.stat().st_ino) == initial
    else:
        raise AssertionError("indexing replaced an existing version")
    return {"consumer_sha256": digest(binary), "catalogs": results,
            "wrong_feed_and_day_refused": True, "existing_catalog_preserved": True}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("binary", "catalogs", "archives"):
        parser.add_argument(key, type=lambda name: Path(name).resolve())
    print(json.dumps(check(**vars(parser.parse_args())), indent=2))
