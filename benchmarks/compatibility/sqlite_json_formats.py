"""Compare SQLite JSON representations against an existing database and its callers."""

import argparse
from contextlib import contextmanager
import ctypes as c
from hashlib import sha3_256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZipFile


RELEASES = {
    "3.44.2": ("3440200", "bd70b012e2d1b3efa132d905224cd0ab476a69b892f8c6b21135756ec7ffbb13"),
    "3.45.0": ("3450000", "f56d8e5e8c61d87b957f1cc60b3042c134d7bc0ca3aba002e6999e8f0af310a3"),
    "3.45.1": ("3450100", "0474604df9e1b69a5544295dd046aad954749279780d557da80f44b958100295"),
}

DOCUMENTS = {"array": "[1,2]", "object": '{"id":30,"ok":true}'}
COLLISIONS = (456, 457, 458)
LEGACY = {
    **{f"text_{name}": value for name, value in DOCUMENTS.items()},
    **{f"legacy_{name}": value for name, value in DOCUMENTS.items()},
    **{f"legacy_{value}": f"3{value}" for value in COLLISIONS},
}
MODERN = {"binary_object": DOCUMENTS["object"], **{f"binary_{value}": str(value) for value in COLLISIONS}}
UNQUALIFIED = "json(body)"
CAST_ALL = "json(CAST(body AS TEXT))"
FROM_ORIGIN = "json(CASE WHEN origin = 'legacy' THEN CAST(body AS TEXT) ELSE body END)"


def build(archives, work, version):
    release, expected = RELEASES[version]
    name = f"sqlite-amalgamation-{release}"
    with ZipFile(archives / f"{name}.zip") as archive:
        contents = archive.read(f"{name}/sqlite3.c")
    if sha3_256(contents).hexdigest() != expected:
        raise ValueError(f"the SQLite {version} amalgamation differs from the published digest")
    source = work / f"sqlite-{version}.c"
    source.write_bytes(contents)
    library = work / f"sqlite-{version}.so"
    subprocess.run(["clang", "-shared", "-fPIC", "-O2", "-DSQLITE_THREADSAFE=0",
                    "-DSQLITE_OMIT_LOAD_EXTENSION", source, "-o", library], check=True, timeout=120)
    return library


class SqlError(ValueError):
    pass


@contextmanager
def connect(library, path, version):
    engine = c.CDLL(str(library))
    engine.sqlite3_libversion.restype = c.c_char_p
    if engine.sqlite3_libversion().decode() != version:
        raise ValueError("unexpected SQLite version")
    handle = c.c_void_p()
    callback_type = c.CFUNCTYPE(c.c_int, c.c_void_p, c.c_int, c.POINTER(c.c_char_p), c.c_void_p)
    engine.sqlite3_open.argtypes = (c.c_char_p, c.POINTER(c.c_void_p))
    engine.sqlite3_exec.argtypes = (c.c_void_p, c.c_char_p, callback_type, c.c_void_p, c.c_void_p)
    engine.sqlite3_close.argtypes = (c.c_void_p,)
    engine.sqlite3_errmsg.argtypes = (c.c_void_p,)
    engine.sqlite3_errmsg.restype = c.c_char_p

    def sql(statement):
        result = []

        @callback_type
        def read(_, count, fields, _names):
            result.append([fields[index].decode() if fields[index] is not None else None
                           for index in range(count)])
            return 0

        code = engine.sqlite3_exec(handle, statement.encode(), read, None, None)
        if code != 0:
            raise SqlError(engine.sqlite3_errmsg(handle).decode())
        return result

    try:
        if engine.sqlite3_open(bytes(path), c.byref(handle)) != 0:
            raise SqlError(engine.sqlite3_errmsg(handle).decode())
        yield sql
    finally:
        engine.sqlite3_close(handle)


def insert(sql, name, origin, expression):
    sql(f"INSERT INTO documents VALUES ('{name}', '{origin}', {expression})")


def observe(sql, expected, expression):
    differences = {}
    for name, required in expected.items():
        try:
            [[actual]] = sql(f"SELECT {expression} FROM documents WHERE name = '{name}'")
        except SqlError as error:
            differences[name] = {"error": str(error), "expected": required}
        else:
            if actual != required:
                differences[name] = {"actual": actual, "expected": required}
    return {"checked": len(expected), "differences": differences}


def collect(archives, work):
    libraries = {version: build(archives, work, version) for version in RELEASES}
    database = work / "documents.sqlite3"
    before, upgrade, restored = RELEASES
    with connect(libraries[before], database, before) as sql:
        sql("CREATE TABLE documents(name TEXT PRIMARY KEY, origin TEXT NOT NULL, body BLOB NOT NULL)")
        for name, value in LEGACY.items():
            expression = f"'{value}'" if name.startswith("text_") else f"x'{value.encode().hex()}'"
            insert(sql, name, name.split("_")[0], expression)
        old = observe(sql, LEGACY, UNQUALIFIED)

    observations = {before: {"unqualified": old}}
    all_documents = LEGACY | MODERN
    collisions = {}
    for version in (upgrade, restored):
        with connect(libraries[version], database, version) as sql:
            results = {"old_database": observe(sql, LEGACY, UNQUALIFIED)}
            if version == upgrade:
                for name, value in MODERN.items():
                    insert(sql, name, "binary", f"jsonb('{value}')")
                for value in COLLISIONS:
                    rows = sql(f"SELECT typeof(body), hex(body) FROM documents "
                               f"WHERE name IN ('binary_{value}', 'legacy_{value}') ORDER BY name")
                    if len(rows) != 2 or rows[0] != rows[1] or rows[0][0] != "blob":
                        raise ValueError(f"the same BLOB should represent two distinct values: {rows}")
                    collisions[str(value)] = {"hex": rows[0][1], "legacy": f"3{value}", "binary": str(value)}
            results["mixed_database"] = observe(sql, all_documents, UNQUALIFIED)
            results["cast_all"] = observe(sql, all_documents, CAST_ALL)
            results["use_origin"] = observe(sql, all_documents, FROM_ORIGIN)
            observations[version] = results
        # The next connection will see the same file, including genuine JSONB rows.

    with connect(libraries[restored], database, restored) as sql:
        sql("UPDATE documents SET body = CAST(body AS TEXT), origin = 'text' WHERE origin = 'legacy'")
    with connect(libraries[restored], database, restored) as sql:
        normalized = observe(sql, all_documents, UNQUALIFIED)
    legacy_collisions = {f"legacy_{value}": {"actual": str(value), "expected": f"3{value}"}
                         for value in COLLISIONS}
    missing_legacy_support = {f"legacy_{name}": {"error": "malformed JSON", "expected": value}
                              for name, value in DOCUMENTS.items()}
    if (old["differences"] or normalized["differences"]
            or observations[upgrade]["old_database"]["differences"] != legacy_collisions | missing_legacy_support
            or observations[restored]["old_database"]["differences"] != legacy_collisions):
        raise ValueError("the historical SQL behavior differs from the expected compatibility changes",
                         observations, normalized)
    for version in (upgrade, restored):
        results = observations[version]
        if (results["use_origin"]["differences"]
                or set(results["cast_all"]["differences"]) != set(MODERN)
                or results["mixed_database"]["differences"] != results["old_database"]["differences"]):
            raise ValueError("the provenance-aware policy should preserve both formats", version, results)
    return dict(sqlite_source_sha3_256={version: digest for version, (_, digest) in RELEASES.items()},
                collisions=collisions, observations=observations, after_normalization=normalized)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path, help="directory containing the three official amalgamation ZIPs")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-sqlite-json-") as name:
        result = collect(args.archives, Path(name))
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
