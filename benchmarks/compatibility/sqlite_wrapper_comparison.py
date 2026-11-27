"""Compare native SQLite lifecycle behavior with released Rust and C++ wrappers."""

from argparse import ArgumentParser
from contextlib import closing
import json
import os
from pathlib import Path
from shutil import copyfile, copytree
import sqlite3
import subprocess
from tempfile import TemporaryDirectory

from benchmarks.compatibility import sqlite_close_retry, sqlite_finalize
from benchmarks.compatibility.zlib_count_contract import command
from benchmarks.migration.api_migration import ROOT


SOURCES = Path(__file__).resolve().with_name("sqlite_wrappers")
SQLITE_VERSION = "3.45.3"
SQLITE_RELEASE = ("3450300", "21dbe688a71b449d28e2a8ec6a43e7520e54df456e02b6d4f6a1d1c7a998c826")
SQLITE_CPP_TAG = "3.4.0"
SQLITE_CPP_COMMIT = "df0a28ca9733f687ab7ce77f070c0df84368a45e"
RUSQLITE_VERSION = "0.41.1"

RUST_PREMATURE_CLOSE = """
fn main() {
    let db = rusqlite::Connection::open_in_memory().unwrap();
    let mut statement = db.prepare("SELECT 7").unwrap();
    db.close().unwrap();
    let value: i32 = statement.query_row([], |row| row.get(0)).unwrap();
    assert_eq!(value, 7);
}
"""
CPP_PREMATURE_CLOSE = """
#include <SQLiteCpp/SQLiteCpp.h>
#include <optional>
int main() {
    std::optional<SQLite::Statement> statement;
    {
        SQLite::Database db(":memory:");
        statement.emplace(db, "SELECT 7");
    }
    statement->executeStep();
}
"""


def build_rust(root, include, archive):
    crate, target = root / "rust", root / "rust-target"
    copytree(SOURCES / "rust", crate)
    copyfile(archive, include / "libsqlite3.a")
    env = {**os.environ, "SQLITE3_LIB_DIR": str(include), "SQLITE3_INCLUDE_DIR": str(include),
           "SQLITE3_STATIC": "1", "SQLITE3_NO_PKG_CONFIG": "1"}
    options = ["--locked", "--offline", "--target-dir", target]
    name = "mizume-sqlite-wrapper-probe"
    command(["cargo", "build", *options, "--release", "--bin", name], crate, env=env)

    malformed = crate / "src/bin"
    malformed.mkdir()
    (malformed / "premature-close.rs").write_text(RUST_PREMATURE_CLOSE)
    check = subprocess.run(
        ["cargo", "check", *options, "--bin", "premature-close", "--message-format=json"],
        cwd=crate, env=env, capture_output=True, timeout=90,
    )
    codes = set()
    for line in check.stdout.splitlines():
        item = json.loads(line)
        if item["reason"] == "compiler-message" and item["message"]["level"] == "error":
            diagnostic = item["message"]["code"]
            if diagnostic is not None:
                codes.add(diagnostic["code"])
    assert check.returncode == 101 and codes == {"E0505"}, (codes, check.stdout, check.stderr)
    return target / "release" / name, sorted(codes)


def build_cpp(root, repository, include, archive):
    commit = command(["git", "rev-parse", f"{SQLITE_CPP_TAG}^{{commit}}"], repository).decode().strip()
    if commit != SQLITE_CPP_COMMIT:
        raise ValueError(f"SQLiteCpp {SQLITE_CPP_TAG} must resolve to {SQLITE_CPP_COMMIT}")
    upstream = root / "sqlitecpp"
    upstream.mkdir()
    command(["tar", "-x", "-f", "-"], upstream, stdin=command(["git", "archive", commit], repository))
    flags = ["clang++", "-std=c++20", "-DSQLITE_OMIT_LOAD_EXTENSION", "-I", upstream / "include", "-I", include]
    executable = root / "sqlite-cpp-probe"
    files = sorted((upstream / "src").glob("*.cpp"))
    command([*flags, "-O2", SOURCES / "cpp.cpp", *files, archive, "-o", executable], root)
    source = root / "premature-close.cpp"
    source.write_text(CPP_PREMATURE_CLOSE)
    command([*flags, "-fsyntax-only", source], root)  # This invalid lifetime is never executed.
    return executable


def observe_wrapper(binary, root):
    root.mkdir()
    observations = {}
    for locked in (False, True):
        for complete in (False, True):
            lock = "locked" if locked else "unlocked"
            mode = "complete" if complete else "first_row"
            path = root / f"{lock}-{mode}.sqlite"
            output = command([binary, SQLITE_VERSION, path, "lock" if locked else "open", mode], root)
            observed = tuple(map(int, output.split()))
            with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
                saved = [id_ for id_, in db.execute("SELECT id FROM jobs ORDER BY id")]
            expected_status = sqlite3.SQLITE_BUSY if locked and complete else sqlite3.SQLITE_OK
            assert observed == (2, expected_status), (binary, mode, locked, observed)
            assert saved == ([1] if locked else [1, 2]), (binary, mode, locked, saved)
            observations[f"{lock}_{mode}"] = dict(decoded_id=observed[0], status=observed[1], persisted_rows=saved)
    retry = tuple(map(int, command([binary, SQLITE_VERSION, "retry"], root).split()))
    assert retry == (sqlite3.SQLITE_BUSY, 7, sqlite3.SQLITE_OK), (binary, retry)
    return dict(returning=observations, close=dict(first_status=retry[0], pending_value=retry[1], final_status=retry[2]))


def run(binary, archives, cpp, root):
    assets, include = root / "archives", root / "sqlite"
    assets.mkdir()
    archive, _ = sqlite_finalize.build(archives, include, assets, SQLITE_VERSION, release=SQLITE_RELEASE, threadsafe=1)
    rust_binary, rust_diagnostics = build_rust(root, include, archive)
    cpp_binary = build_cpp(root, cpp, include, archive)
    rust = observe_wrapper(rust_binary, root / "rust-cases")
    cpp = observe_wrapper(cpp_binary, root / "cpp-cases")
    assert rust == cpp

    finalize_root, retry_root = root / "finalize", root / "retry"
    finalize_root.mkdir()
    retry_root.mkdir()
    releases = {SQLITE_VERSION: SQLITE_RELEASE}
    finalize = sqlite_finalize.run(binary, archives, finalize_root, releases=releases, threadsafe=1)
    close = sqlite_close_retry.run(binary, archives, retry_root, releases=releases, threadsafe=1)
    product = finalize["versions"][SQLITE_VERSION]["result"]
    samples = {}
    for case, control in (("unlocked", "unlocked_complete"), ("blocked_at_finish", "locked_complete")):
        source = rust["returning"][control]
        measured = product[case]
        assert (measured["result"], measured["persisted_rows"]) == (source["status"], source["persisted_rows"])
        samples[case] = measured
    close_version = close["versions"][SQLITE_VERSION]
    assert close_version["raw"]["first_close"][1] == rust["close"]["first_status"]
    assert close_version["release"]["close_result"][1]["status"] == rust["close"]["final_status"]
    return dict(
        sqlite_version=SQLITE_VERSION, sqlite_threadsafe=1,
        sqlitecpp=dict(version=SQLITE_CPP_TAG, commit=SQLITE_CPP_COMMIT, accepts_premature_close_syntax=True, **cpp),
        rusqlite=dict(version=RUSQLITE_VERSION, premature_close_errors=rust_diagnostics, **rust),
        mizume=dict(sha256=finalize["mizume_sha256"], returning=samples,
                    missing_completion_errors=finalize["rejected_missing_result"],
                    close=close_version["release"], close_errors=close["rejected_changes"]),
    )


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path)
    parser.add_argument("sqlitecpp", type=Path, help="local Git repository containing the pinned SQLiteCpp tag")
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-sqlite-wrappers-") as tmp:
        result = run(args.binary.resolve(), args.archives.resolve(), args.sqlitecpp.resolve(), Path(tmp).resolve())
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
