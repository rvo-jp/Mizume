"""Replay the SQLite worker's error termination contract in two SQLx releases."""

from argparse import ArgumentParser
from contextlib import closing
from itertools import product
import json
import re
from pathlib import Path
from shutil import copyfile, copytree
import sqlite3
from tempfile import TemporaryDirectory
import tomllib

from benchmarks.compatibility.zlib.zlib_count_contract import command


FIXTURE = Path(__file__).resolve().with_name("sqlx_stream")
OLD, FIXED = "0.8.3", "0.8.5"
SQLITE = "3.46.0"
LIMIT = 6
CONSTRAINT = "error:1555"
APIS = ("fetch_many", "fetch", "execute_many", "fetch_all", "fetch_optional")
SCENARIOS = ("success", "first_error", "error_after_row", "error_after_write")
SETUP = "CREATE TABLE jobs(id INTEGER PRIMARY KEY); INSERT INTO jobs VALUES (1);"
STATEMENTS = {
    "success": ("INSERT INTO jobs VALUES (2);", "SELECT id FROM jobs WHERE id = 2;"),
    "first_error": ("INSERT INTO jobs VALUES (1);", "INSERT INTO jobs VALUES (2);"),
    "error_after_row": (
        "SELECT id FROM jobs WHERE id = 1;", "INSERT INTO jobs VALUES (1);", "INSERT INTO jobs VALUES (2);",
    ),
    "error_after_write": (
        "INSERT INTO jobs VALUES (2);", "INSERT INTO jobs VALUES (1);", "INSERT INTO jobs VALUES (3);",
    ),
}
# Expected events emitted by the common fetch_many path before error or end.
PRODUCER_PREFIX = {
    "success": ["changes:1", "row:2", "changes:1"],
    "first_error": [],
    "error_after_row": ["row:1", "changes:1"],
    "error_after_write": ["changes:1"],
}


def expected_events(version, api, scenario):
    prefix = PRODUCER_PREFIX[scenario]
    failed = scenario != "success"
    if api in ("fetch_all", "fetch_optional"):
        rows = [event for event in prefix if event.startswith("row:")]
        if api == "fetch_optional" and rows:
            return rows[:1]
        if failed:
            return [CONSTRAINT]
        return rows

    if api != "fetch_many":
        kind = "row:" if api == "fetch" else "changes:"
        prefix = [event for event in prefix if event.startswith(kind)]
    if not failed:
        return [*prefix, "end"]
    if version == FIXED:
        return [*prefix, CONSTRAINT, "end"]
    return [*prefix, *([CONSTRAINT] * (LIMIT - len(prefix))), "limit"]


def observe(project, binary, version, *, behavior=None):
    report = {}
    for api, scenario in product(APIS, SCENARIOS):
        path = project / f"{version}-{api}-{scenario}.sqlite"
        engine, *events = command([binary, path, api, " ".join(STATEMENTS[scenario])], project).decode().split()
        assert engine == SQLITE, (version, engine)
        expected = expected_events(behavior or version, api, scenario)
        assert events == expected, (version, api, scenario, events, expected)
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
            rows = [id_ for id_, in db.execute("SELECT id FROM jobs ORDER BY id")]
        expected_rows = [1, 2] if scenario in ("success", "error_after_write") else [1]
        assert rows == expected_rows, (version, api, scenario, rows)
        report.setdefault(api, {})[scenario] = dict(events=events, persisted_rows=rows)
    return report


def build_worker_backport(project, target, *, offline):
    options = ["--offline"] if offline else []
    metadata = json.loads(command(["cargo", "metadata", "--locked", "--format-version", "1", *options], project))
    upstream, = [Path(package["manifest_path"]).parent for package in metadata["packages"]
                 if package["name"] == "sqlx-sqlite" and package["version"] == OLD]
    patched = project.parent / "sqlx-sqlite"
    copytree(upstream, patched)
    worker = patched / "src/connection/worker.rs"
    code = worker.read_text()
    code, sites = re.subn(
        r"^([ \t]*)if tx\.send\(res\)\.is_err\(\) \{$",
        r"\1let has_error = res.is_err();\n\1if tx.send(res).is_err() || has_error {",
        code, flags=re.M,
    )
    assert sites == 2, sites
    worker.write_text(code)
    manifest = project / "Cargo.toml"
    patch = f"\n[patch.crates-io]\nsqlx-sqlite = {{ path = {json.dumps(str(patched))} }}\n"
    manifest.write_text(manifest.read_text() + patch)
    command(["cargo", "build", "--offline", "--target-dir", target], project)

    def packages(path):
        return {(package["name"], package["version"]): package
                for package in tomllib.loads(path.read_text())["package"]}

    before = packages(FIXTURE / f"{OLD}.lock")
    after = packages(project / "Cargo.lock")
    original, local = (lock.pop(("sqlx-sqlite", OLD)) for lock in (before, after))
    assert before == after
    assert original.pop("source").startswith("registry+")
    assert len(original.pop("checksum")) == 64
    assert original == local
    return sites


def prepare_project(project):
    project.mkdir()
    copytree(FIXTURE / "src", project / "src")


def pin_version(project, version):
    manifest = (FIXTURE / "Cargo.toml").read_text()
    assert manifest.count(f'"={OLD}"') == 1
    (project / "Cargo.toml").write_text(manifest.replace(f'"={OLD}"', f'"={version}"'))
    copyfile(FIXTURE / f"{OLD}.lock", project / "Cargo.lock")
    if version == FIXED:
        command(["git", "apply", "--unidiff-zero", FIXTURE / f"{FIXED}.patch"], project)


def run(root, *, offline=False):
    project, target = root / "project", root / "target"
    prepare_project(project)
    builds, backport = {}, None
    for version in (OLD, FIXED):
        pin_version(project, version)
        build = ["cargo", "build", "--locked", "--target-dir", target]
        if offline:
            build.append("--offline")
        command(build, project)
        binary = target / "debug" / "mizume-sqlx-replay"
        builds[version] = observe(project, binary, version)
        if version == OLD:
            sites = build_worker_backport(project, target, offline=offline)
            backport = observe(project, binary, "backport", behavior=FIXED)
    assert backport == builds[FIXED]
    return dict(sqlite=SQLITE, event_limit=LIMIT, builds=builds,
                worker_backport=dict(sqlx=OLD, changed_send_sites=sites, matches_release=FIXED,
                                     cases=sum(map(len, backport.values()))))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="require pre-fetched Cargo dependencies")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-sqlx-stream-") as tmp:
        report = run(Path(tmp).resolve(), offline=args.offline)
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
