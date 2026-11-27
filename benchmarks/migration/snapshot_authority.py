"""Prototype immutable SPG snapshots with a conditional authoritative pointer."""
from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
from platform import machine, system
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from threading import Barrier
from time import perf_counter

from benchmarks.migration.concurrent_git import git
from benchmarks.migration.test_release_probe import initialized_executable
from benchmarks.native.graph_memory import seed
from benchmarks.recovery.literal_repair_replay import call


class GitAuthority:
    current_ref = "refs/mizume/current"

    def __init__(self, root):
        root.mkdir()
        self.root = root
        git(root, "init", "--bare", "--quiet")

    def put(self, contents):
        process = subprocess.run(["git", "-C", self.root, "hash-object", "-w", "--stdin"],
                                 input=contents, check=True, capture_output=True, timeout=20)
        digest = process.stdout.decode().strip()
        git(self.root, "update-ref", f"refs/mizume/pending/{digest}", digest)
        return digest

    def current(self):
        return git(self.root, "rev-parse", "--verify", self.current_ref).stdout.strip()

    def snapshot(self, digest):
        return subprocess.check_output(["git", "-C", self.root, "cat-file", "blob", digest], timeout=20)

    def compare_and_set(self, old, new):
        operation = ["update-ref", "--no-deref", self.current_ref, new, old or "0" * len(new)]
        return git(self.root, *operation, check=False).returncode == 0


class SqliteAuthority:
    def __init__(self, root):
        root.mkdir()
        self.path = root / "snapshots.sqlite3"
        with closing(self.connect()) as db:
            db.executescript("""
                PRAGMA journal_mode = WAL;
                CREATE TABLE snapshot (digest TEXT PRIMARY KEY, data BLOB NOT NULL);
                CREATE TABLE ref (name TEXT PRIMARY KEY, digest TEXT REFERENCES snapshot(digest));
                INSERT INTO ref(name, digest) VALUES ('current', NULL);
            """)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        db.execute("PRAGMA foreign_keys = ON")
        return db

    def put(self, contents):
        digest = sha256(contents).hexdigest()
        with closing(self.connect()) as db:
            db.execute("INSERT OR IGNORE INTO snapshot(digest, data) VALUES (?, ?)", (digest, contents))
        return digest

    def current(self):
        with closing(self.connect()) as db:
            return db.execute("SELECT digest FROM ref WHERE name='current'").fetchone()[0]

    def snapshot(self, digest):
        with closing(self.connect()) as db:
            return db.execute("SELECT data FROM snapshot WHERE digest=?", (digest,)).fetchone()[0]

    def compare_and_set(self, old, new):
        with closing(self.connect()) as db:
            changed = db.execute("UPDATE ref SET digest = ? WHERE name='current' AND digest IS ?",
                                 (new, old)).rowcount
            return changed == 1


def edit_from(binary, snapshot, folder, *, name, pin):
    folder.mkdir()
    project = folder / "draft.spg.json"
    project.write_bytes(snapshot)
    before = json.loads(snapshot)
    reply, receipt = call(binary, project, "apply", dict(revision=before["revision"], verify=pin, edits=[
        dict(op="insert", node=dict(kind="requirement", statement=name, targets=[before["entry"]],
                                     retained=True, exit_code=17)),
    ]))
    if reply["isError"] or receipt["revision"] != before["revision"] + 1:
        raise ValueError(receipt)
    return project.read_bytes()


def race(binary, root, factory):
    root.mkdir()
    exported = initialized_executable(binary, root)
    subprocess.run([binary, "track-ids", exported], check=True, capture_output=True, timeout=30)
    common = exported.read_bytes()
    authority = factory(root / "authority")
    current = authority.put(common)
    assert authority.compare_and_set(None, current)
    candidates = [
        edit_from(binary, authority.snapshot(current), root / f"edit-{index}", name=statement, pin=True)
        for index, statement in enumerate(("Retain invocation A", "Retain invocation B"))
    ]
    origins = [json.loads(blob)["tracked_ids"]["origins"] for blob in candidates]
    assert len(origins[0]) == len(origins[1]) == 1 and origins[0].keys() == origins[1].keys()
    assert origins[0] != origins[1]
    staged = [authority.put(blob) for blob in candidates]
    git(root, "init", "--quiet", "--initial-branch=base")
    git(root, "add", exported.name)
    git(root, "commit", "--quiet", "-m", "Materialize the starting snapshot")
    git(root, "switch", "--quiet", "-c", "other")
    external = json.loads(common)
    external["nodes"][str(external["nodes"][str(external["entry"])]["result"])]["value"] = 29
    exported.write_text(json.dumps(external) + "\n")
    git(root, "commit", "--quiet", "-am", "Record another exported snapshot")
    external_bytes = exported.read_bytes()
    git(root, "switch", "--quiet", "base")
    assert exported.read_bytes() == common
    git(root, "switch", "--quiet", "other")
    assert exported.read_bytes() == external_bytes
    gate = Barrier(2)

    def promote(digest):
        gate.wait(timeout=10)
        return authority.compare_and_set(current, digest)

    with ThreadPoolExecutor(max_workers=2) as workers:
        accepted = list(workers.map(promote, staged))
    assert accepted.count(True) == 1 and accepted.count(False) == 1
    winner = accepted.index(True)
    rejected = staged[1 - winner]
    assert authority.current() == staged[winner]
    assert authority.snapshot(authority.current()) == candidates[winner]
    assert authority.snapshot(rejected) == candidates[1 - winner]
    assert authority.snapshot(current) == common and exported.read_bytes() == external_bytes
    assert not authority.compare_and_set(current, rejected)
    return dict(accepted=1, stale=1, recovered_rejected_candidate=True,
                preserved_export_after_git_switch=True, common_retained=True, distinct_allocations=True)


def storage_time(snapshot, candidate, root, factories, repetitions):
    timings = {}
    for factory in factories:
        rows = []
        for trial in range(repetitions):
            authority = factory(root / f"{factory.__name__}-{trial}")
            initial = authority.put(snapshot)
            assert authority.compare_and_set(None, initial)
            start = perf_counter()
            current = authority.current()
            assert authority.snapshot(current) == snapshot
            loaded = perf_counter()
            chosen = authority.put(candidate)
            stored = perf_counter()
            assert authority.compare_and_set(current, chosen)
            finished = perf_counter()
            assert authority.snapshot(authority.current()) == candidate
            rows.append(dict(load_ms=(loaded-start)*1000, store_ms=(stored-loaded)*1000,
                             advance_ms=(finished-stored)*1000))
        timings[factory.__name__] = rows
    return timings


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--functions", type=int, default=20_000)
    parser.add_argument("--repetitions", type=int, default=5)
    args = parser.parse_args()
    if args.functions < 1 or args.repetitions < 1:
        parser.error("functions and repetitions must be positive")
    binary = args.binary.resolve()
    factories = GitAuthority, SqliteAuthority
    with TemporaryDirectory() as temporary:
        root = Path(temporary).resolve()
        races = {}
        for factory in factories:
            results = [race(binary, root / f"race-{factory.__name__}-{index}", factory)
                       for index in range(3)]
            if any(result != results[0] for result in results):
                raise ValueError(("inconsistent publication race", results))
            races[factory.__name__] = dict(trials=len(results), **results[0])
        snapshot, last = seed(binary, root / "large", args.functions, 1)
        folder = root / "edit"
        folder.mkdir()
        project = folder / "candidate.spg.json"
        project.write_bytes(snapshot)
        reply, receipt = call(binary, project, "apply", dict(revision=1, edits=[
            dict(op="replace", id=last, node=dict(kind="i32", value=-1)),
        ]))
        assert not reply["isError"], receipt
        candidate = project.read_bytes()
        samples = storage_time(snapshot, candidate, root, factories, args.repetitions)
    print(json.dumps(dict(host=f"{system()} {machine()}", functions=args.functions, bytes=len(snapshot),
                          git=subprocess.check_output(["git", "--version"], text=True).strip(),
                          sqlite=sqlite3.sqlite_version, repetitions=args.repetitions,
                          mizume_sha256=sha256(binary.read_bytes()).hexdigest(),
                          races=races, samples=samples), indent=2))


if __name__ == "__main__":
    main()
