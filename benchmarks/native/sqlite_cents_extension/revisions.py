"""Read the same database from two connections with independently loaded libraries."""
import argparse
from contextlib import closing
from hashlib import file_digest
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory


def register(connection, extension):
    connection.enable_load_extension(True)
    try:
        connection.load_extension(str(extension), entrypoint="sqlite3_auditcents_init")
    finally:
        connection.enable_load_extension(False)


def check(scalar, aggregate):
    original = [(267,), (-267,), (None,), (12,)]
    query = "SELECT audit_cents(amount) FROM sample ORDER BY rowid"
    with TemporaryDirectory(prefix="sqlite-cents-versions-") as scratch:
        database = Path(scratch) / "sample.sqlite"
        with closing(sqlite3.connect(database)) as writer:
            writer.execute("CREATE TABLE sample (amount)")
            writer.executemany("INSERT INTO sample VALUES (?)", [(2.675,), (-2.675,), (None,), (0.125,)])
            writer.commit()
        with database.open("rb") as data:
            fixed = file_digest(data, "sha256").hexdigest()
        uri = f"{database.as_uri()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as old, closing(sqlite3.connect(uri, uri=True)) as new:
            register(old, scalar)
            active = old.execute(query)
            assert active.fetchone() == original[0]
            register(new, aggregate)
            assert new.execute(query).fetchall() == original
            assert new.execute("SELECT audit_sum_cents(audit_cents(amount)) FROM sample").fetchone() == (12,)
            assert active.fetchall() == original[1:]
            names = old.execute("SELECT name FROM pragma_function_list WHERE name LIKE 'audit_%'").fetchall()
            assert names == [("audit_cents",)], names
        with closing(sqlite3.connect(uri, uri=True)) as reopened:
            register(reopened, aggregate)
            assert reopened.execute(query).fetchall() == original
        with database.open("rb") as data:
            assert file_digest(data, "sha256").hexdigest() == fixed
    return dict(sqlite_version=sqlite3.sqlite_version, old_active_result_preserved=True,
                new_aggregate_isolated_to_its_connection=True,
                unchanged_sql_reopened_with_new_library=True, database_preserved=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ("scalar", "aggregate"):
        parser.add_argument(argument, type=lambda name: Path(name).resolve())
    print(json.dumps(check(**vars(parser.parse_args())), indent=2))
