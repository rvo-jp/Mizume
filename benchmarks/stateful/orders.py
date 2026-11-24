"""Reproduce the embedded SQL control for the evolving daily-orders requirement."""
import json
import os
from pathlib import Path
import random
import sqlite3
import subprocess
import sys
import tempfile


def connect(path):
    return sqlite3.connect(path, isolation_level=None)


def require(actual, expected, stage):
    if actual != expected:
        raise AssertionError(f"{stage}: got {actual}, expected {expected}")


def contribution_view(basis):
    # The calibration calls this with one of two trusted schema column names.
    return f"""CREATE VIEW contributions(id, day, customer, cents) AS
               SELECT id, {basis}, customer, cents FROM orders WHERE paid"""


def install(db, buyers, invalidate_old):
    db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE orders(id INTEGER PRIMARY KEY, booked INTEGER NOT NULL,
            settled INTEGER NOT NULL, customer INTEGER NOT NULL, cents INTEGER NOT NULL,
            paid INTEGER NOT NULL CHECK (paid IN (0,1)));
        CREATE INDEX booked_orders ON orders(booked) WHERE paid;
        CREATE TABLE daily(day INTEGER PRIMARY KEY, revenue INTEGER, buyers INTEGER);
        CREATE TABLE dirty(day INTEGER PRIMARY KEY);
    """)
    db.execute(contribution_view("booked"))
    db.execute(f"""CREATE VIEW totals(day, revenue, buyers) AS
                   SELECT day, sum(cents), {buyers} FROM contributions GROUP BY day""")
    # Observe the projection before and after the write. The triggers know
    # neither the date policy nor the implementation of the aggregates.
    for op in ("INSERT", "UPDATE", "DELETE"):
        if op != "INSERT" and invalidate_old:
            db.execute(f"""CREATE TRIGGER mark_{op} BEFORE {op} ON orders BEGIN
                INSERT INTO dirty SELECT day FROM contributions WHERE id=OLD.id ON CONFLICT DO NOTHING;
                END""")
        new_keys = ""
        if op != "DELETE":
            new_keys = "INSERT INTO dirty SELECT day FROM contributions WHERE id=NEW.id ON CONFLICT DO NOTHING;"
        db.execute(f"""CREATE TRIGGER refresh_{op} AFTER {op} ON orders BEGIN
            {new_keys}
            DELETE FROM daily WHERE day IN (SELECT day FROM dirty);
            INSERT INTO daily SELECT * FROM totals WHERE day IN (SELECT day FROM dirty);
            DELETE FROM dirty;
            END""")


def migrate(db, interrupt=False):
    db.execute("BEGIN IMMEDIATE")
    db.execute("DROP VIEW contributions")
    db.execute(contribution_view("settled"))
    db.execute("CREATE INDEX settled_orders ON orders(settled) WHERE paid")
    db.execute("DELETE FROM daily")
    if interrupt:
        os._exit(79)  # Only invoked in a child against its temporary database.
    db.execute("INSERT INTO daily SELECT * FROM totals")
    db.commit()


def result(db):
    return db.execute("SELECT day, revenue, buyers FROM daily ORDER BY day").fetchall()


def oracle(rows, basis):
    amounts, customers = {}, {}
    for booked, settled, customer, cents, paid in rows.values():
        if paid:
            day = settled if basis == "settled" else booked
            amounts[day] = amounts.get(day, 0) + cents
            customers.setdefault(day, set()).add(customer)
    return [(d, amounts[d], len(customers[d])) for d in sorted(amounts)]


def events():
    # Shared buyer, partial and last cancellation, moved order, empty day,
    # zero-value paid order, and two nonempty days across the cutover.
    yield from [(1, (1, 3, 7, 200, 1)), (2, (1, 3, 7, 400, 1)),
                (2, None), (1, (1, 3, 7, 200, 0)), (3, (2, 4, 8, 0, 1)),
                (4, (2, 5, 9, 90, 1)), (3, (6, 8, 9, 180, 1))]
    rng = random.Random(1201)
    for _ in range(180):
        order_id = rng.randrange(24)
        booked = rng.randrange(9)
        row = (booked, booked + rng.randrange(4), rng.randrange(6),
               rng.randrange(500), rng.randrange(2))
        yield order_id, row if rng.randrange(8) else None


def write_event(db, key, row):
    if row is None:
        db.execute("DELETE FROM orders WHERE id=?", (key,))
    else:
        db.execute("""INSERT INTO orders VALUES(?,?,?,?,?,?) ON CONFLICT(id)
            DO UPDATE SET booked=excluded.booked, settled=excluded.settled,
            customer=excluded.customer, cents=excluded.cents, paid=excluded.paid""",
                   (key, *row))


def run(path, buyers="count(DISTINCT customer)", invalidate_old=True):
    rows = {}
    db = connect(path)
    try:
        install(db, buyers, invalidate_old)
        basis = "booked"
        checks = 0
        for step, (key, row) in enumerate(events(), 1):
            if step == 8:
                old = oracle(rows, "booked")
                new = oracle(rows, "settled")
                if old == new:
                    raise AssertionError("fixture does not distinguish the two date policies")
                child = subprocess.run([sys.executable, __file__, "interrupt", str(path)])
                require(child.returncode, 79, "crash fixture")
                db.close()
                db = connect(path)
                require(result(db), old, "reopened after interrupted migration")
                require(db.execute("SELECT * FROM totals ORDER BY day").fetchall(),
                        old, "rule after interrupted migration")
                reader = connect(path)
                try:
                    reader.execute("BEGIN")
                    require(result(reader), old, "reader before commit")
                    migrate(db)
                    require(result(reader), old, "pinned reader after commit")
                    reader.commit()
                    require(result(reader), new, "reader on new revision")
                finally:
                    reader.close()
                # Continued writes also check that the migrated rule survived reopening.
                db.close()
                db = connect(path)
                basis = "settled"
            write_event(db, key, row)
            if row is None:
                rows.pop(key, None)
            else:
                rows[key] = row
            expected = oracle(rows, basis)
            require(result(db), expected, f"event {step}")
            require(db.execute("SELECT * FROM totals ORDER BY day").fetchall(),
                    expected, f"view at event {step}")
            checks += 1
        return checks
    finally:
        db.close()


def main():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        checks = run(root / "good.db")
        rejected = {}
        for name, args, witness in [
            ("count_orders_as_buyers", ("count(*)", True), "event 2"),
            ("forget_old_keys", ("count(DISTINCT customer)", False), "event 3"),
        ]:
            try:
                run(root / (name + ".db"), *args)
            except AssertionError as error:
                require(str(error).split(":")[0], witness, name)
                rejected[name] = witness
            else:
                raise AssertionError(f"{name} escaped")
        print(json.dumps(dict(sqlite=sqlite3.sqlite_version, checked_prefixes=checks,
                              mutations=rejected, migration="crash, retry, overlapping reader"),
                         sort_keys=True))


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "interrupt":
        migrate(connect(sys.argv[2]), interrupt=True)
    else:
        main()
