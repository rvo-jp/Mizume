"""Observe a source snapshot and conditionally reconcile two destination records."""
from itertools import product
import json
from pathlib import Path
import tempfile

from orders import connect


def initialize(source, target):
    source.executescript("""
        CREATE TABLE stats(day INTEGER NOT NULL);
        INSERT INTO stats VALUES (4);
    """)
    target.executescript("""
        CREATE TABLE imports(id INTEGER PRIMARY KEY, end_day INTEGER, version INTEGER);
        CREATE TABLE legacy(id INTEGER PRIMARY KEY, end_day INTEGER);
        INSERT INTO imports VALUES (1, 9, 0);
        INSERT INTO legacy VALUES (1, 9);
    """)


def apply(target, observed, version, interrupt):
    target.execute("BEGIN IMMEDIATE")
    try:
        current = target.execute("SELECT end_day, version FROM imports WHERE id=1").fetchone()
        if current is None or current[1] != version:
            outcome = "stale"
        elif observed is None:
            target.execute("DELETE FROM imports WHERE id=1")
            outcome = "removed"
        elif observed < current[0]:
            target.execute("UPDATE imports SET end_day=?, version=version+1 WHERE id=1",
                           (observed,))
            outcome = "shortened"
        else:
            outcome = "kept"
        if outcome in ("removed", "shortened"):
            if interrupt:
                raise InterruptedError("between destination writes")
            target.execute("UPDATE legacy SET end_day=? WHERE id=1", (observed,))
        target.commit()
        return outcome
    except BaseException:
        target.rollback()
        raise


def state(target):
    return (target.execute("SELECT end_day, version FROM imports WHERE id=1").fetchone(),
            target.execute("SELECT end_day FROM legacy WHERE id=1").fetchone()[0])


def trial(source, target, source_day, later, concurrent_target, interrupt):
    source.execute("DELETE FROM stats")
    if source_day is not None:
        source.execute("INSERT INTO stats VALUES (?)", (source_day,))
    observed = source.execute("SELECT max(day) FROM stats").fetchone()[0]
    version = target.execute("SELECT version FROM imports WHERE id=1").fetchone()[0]
    if later:
        source.execute("INSERT INTO stats VALUES (8)")
    if concurrent_target:
        target.executescript("""
            BEGIN;
            UPDATE imports SET end_day=7, version=1 WHERE id=1;
            UPDATE legacy SET end_day=7 WHERE id=1;
            COMMIT;
        """)
    before = state(target)
    try:
        outcome = apply(target, observed, version, interrupt)
    except InterruptedError:
        if state(target) != before:
            raise AssertionError("partial write escaped rollback")
        outcome = apply(target, observed, version, False)
    actual = state(target)
    if concurrent_target:
        expected = ("stale", ((7, 1), 7))
    elif source_day is None:
        expected = ("removed", (None, None))
    elif source_day in (4, 8):
        expected = ("shortened", ((source_day, 1), source_day))
    else:
        expected = ("kept", ((9, 0), 9))
    if (outcome, actual) != expected:
        raise AssertionError((source_day, later, concurrent_target, interrupt, expected, actual))
    apply(target, observed, version, False)  # Replay the same observation.
    if state(target) != actual:
        raise AssertionError("duplicate reconciliation changed a settled target")
    latest = source.execute("SELECT max(day) FROM stats").fetchone()[0]
    return observed, latest, outcome


def main():
    cases = 0
    stale_source_changes = 0
    with tempfile.TemporaryDirectory() as directory:
        for day, later, edit, cut in product([None, 4, 8, 9, 12], [False, True],
                                            [False, True], [False, True]):
            with tempfile.TemporaryDirectory(dir=directory) as case:
                source, target = (connect(Path(case) / name) for name in ("source", "target"))
                try:
                    initialize(source, target)
                    observed, latest, outcome = trial(source, target, day, later, edit, cut)
                finally:
                    target.close()
                    source.close()
                cases += 1
                if observed != latest and outcome in ("removed", "shortened"):
                    stale_source_changes += 1
    if (cases, stale_source_changes) != (40, 4):
        raise AssertionError((cases, stale_source_changes))
    print(json.dumps({"cases": cases, "committed_against_earlier_observation": stale_source_changes}))


if __name__ == "__main__":
    main()
