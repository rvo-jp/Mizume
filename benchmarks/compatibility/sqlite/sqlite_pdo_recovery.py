"""Replay PDO's SQLite statement recovery across three releases and mature wrappers."""

from argparse import ArgumentParser
from contextlib import closing
from itertools import product
import json
import os
from pathlib import Path
from shutil import copyfile, copytree
import sqlite3
from tempfile import TemporaryDirectory

from benchmarks.compatibility.sqlite.sqlite_wrapper_comparison import (
    RUSQLITE_VERSION, SOURCES, SQLITE_CPP_COMMIT, SQLITE_CPP_TAG,
)
from benchmarks.compatibility.zlib.zlib_count_contract import command


FIXTURES = Path(__file__).resolve().with_name("pdo")
PHP_VERSIONS = ("8.4.26", "8.4.27", "8.4.28")
ISOLATED = [(seeded, (key,)) for seeded, key in product((False, True), (1, 2))]
ANCHORS = dict(
    failure_after_success=(False, (1, 1, 2)),
    first_failure=(True, (1, 2, 2, 3)),
)


def write_sequences(seeded, length):
    return [(seeded, keys) for keys in product((1, 2, 3), repeat=length)]


UNSEEDED_PAIRS = write_sequences(False, 2)
SEQUENCES = [*write_sequences(False, 3), *write_sequences(True, 3), ANCHORS["first_failure"]]


def expected(seeded, keys):
    present = {1} if seeded else set()
    statuses = []
    for key in keys:
        statuses.append(sqlite3.SQLITE_CONSTRAINT if key in present else sqlite3.SQLITE_OK)
        present.add(key)
    return dict(statuses=statuses, rows=sorted(present))


def observe(root, entry, seeded, keys):
    path = root / "case.sqlite"
    output = command([*entry, path, str(int(seeded)), *map(str, keys)], root)
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as reader:
        rows = [key for key, in reader.execute("SELECT id FROM jobs ORDER BY id")]
    path.unlink()
    return dict(statuses=list(map(int, output.strip().split(b","))), rows=rows)


def score(root, entry):
    root.mkdir()
    mismatches = {}
    anchors = {}
    for label, cases in (("isolated", ISOLATED), ("unseeded_pairs", UNSEEDED_PAIRS), ("sequences", SEQUENCES)):
        totals = dict(cases=len(cases), status_mismatches=0, stored_row_mismatches=0)
        for seeded, keys in cases:
            observed = observe(root, entry, seeded, keys)
            intended = expected(seeded, keys)
            totals["status_mismatches"] += observed["statuses"] != intended["statuses"]
            totals["stored_row_mismatches"] += observed["rows"] != intended["rows"]
            for name, case in ANCHORS.items():
                if case == (seeded, keys):
                    anchors[name] = observed
        mismatches[label] = totals
    return {**mismatches, "anchors": anchors}


def build_controls(root, repository, sqlite):
    archive = root / "sqlitecpp"
    archive.mkdir()
    revision = command(["git", "rev-parse", f"{SQLITE_CPP_TAG}^{{commit}}"], repository).decode().strip()
    if revision != SQLITE_CPP_COMMIT:
        raise ValueError(f"expected SQLiteCpp commit {SQLITE_CPP_COMMIT}, got {revision}")
    command(["tar", "-xf", "-"], archive, stdin=command(["git", "archive", revision], repository))
    cpp = root / "sqlite-cpp"
    includes = (archive / "include", sqlite / "include")
    lib = sqlite / "lib"
    rpath = f"-Wl,-rpath,{lib}"
    command(["clang++", "-std=c++20", "-O2", *[f"-I{include}" for include in includes],
             FIXTURES / "observe.cpp", *sorted((archive / "src").glob("*.cpp")),
             f"-L{lib}", rpath, "-lsqlite3", "-o", cpp], root)

    crate = root / "rusqlite"
    copytree(SOURCES / "rust", crate)
    copyfile(FIXTURES / "observe.rs", crate / "src/main.rs")
    env = {**os.environ, "SQLITE3_LIB_DIR": str(lib), "SQLITE3_INCLUDE_DIR": str(sqlite / "include"),
           "SQLITE3_NO_PKG_CONFIG": "1"}
    target = root / "cargo-target"
    command(["cargo", "rustc", "--release", "--locked", "--offline", "--target-dir", target,
             "--", "-C", f"link-arg={rpath}"], crate, env=env)
    return cpp, target / "release/mizume-sqlite-wrapper-probe"


def php_results(root, binaries, sqlite_version):
    versions = {}
    for version, binary in zip(PHP_VERSIONS, binaries, strict=True):
        command_prefix = [binary, "-n"]
        actual = command([*command_prefix, "-r", "echo PHP_VERSION;"], root).decode().strip()
        if actual != version:
            raise ValueError(f"expected PHP {version}, got {actual}")
        query = "echo (new PDO('sqlite::memory:'))->query('SELECT sqlite_version()')->fetchColumn();"
        assert command([*command_prefix, "-r", query], root).decode().strip() == sqlite_version
        entry = [*command_prefix, FIXTURES / "observe.php"]
        rows = score(root / version, [*entry, "write"])
        cursor = json.loads(command([*entry, "cursor"], root))
        assert cursor["first"] == "first" and cursor["rejected"] == "conversion_error", cursor
        assert cursor["recovered"] == ["fresh", 2], cursor
        versions[version] = dict(write=rows, stale_cursor=cursor)
    return versions


def run(root, binaries, repository, sqlite):
    cpp, rust = build_controls(root, repository, sqlite)
    sqlite_version = command([cpp, "version"], root).decode().strip()
    assert command([rust, "version"], root).decode().strip() == sqlite_version
    versions = php_results(root, binaries, sqlite_version)
    wrappers = dict(
        rusqlite=score(root / "rust-cases", [rust]),
        sqlitecpp_reset=score(root / "cpp-reset-cases", [cpp, "reset"]),
        sqlitecpp_without_reset=score(root / "cpp-without-reset-cases", [cpp, "native"]),
    )

    clean = wrappers["rusqlite"]
    assert clean == wrappers["sqlitecpp_reset"] == versions["8.4.28"]["write"]
    for scenario in ("isolated", "unseeded_pairs", "sequences"):
        assert clean[scenario]["status_mismatches"] == clean[scenario]["stored_row_mismatches"] == 0
    for release, version in versions.items():
        assert version["write"]["isolated"] == clean["isolated"], (release, version)
    old, broken, fixed = (versions[version] for version in PHP_VERSIONS)
    assert broken["write"]["unseeded_pairs"] == clean["unseeded_pairs"]
    assert old["write"]["anchors"]["failure_after_success"] == clean["anchors"]["failure_after_success"]
    assert old["write"]["anchors"]["first_failure"] != clean["anchors"]["first_failure"]
    assert all(result["rows"] == [1] for result in broken["write"]["anchors"].values()), broken
    assert old["stale_cursor"]["after"] == 2 and broken["stale_cursor"]["after"] is False
    assert fixed["stale_cursor"]["after"] is False
    assert wrappers["sqlitecpp_without_reset"]["sequences"]["stored_row_mismatches"] > 0

    return dict(sqlite=sqlite_version, php=versions, controls=wrappers,
                rusqlite=RUSQLITE_VERSION, sqlitecpp=SQLITE_CPP_TAG)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("sqlite", type=Path, help="prefix containing matching SQLite headers and libraries")
    parser.add_argument("sqlitecpp", type=Path, help="Git repository with SQLiteCpp 3.4.0")
    parser.add_argument("php", type=Path, nargs=3, help="PHP 8.4.26, 8.4.27 and 8.4.28 CLIs, in order")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-pdo-recovery-") as temporary:
        result = run(Path(temporary).resolve(), [binary.resolve() for binary in args.php],
                     args.sqlitecpp.resolve(), args.sqlite.resolve())
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
