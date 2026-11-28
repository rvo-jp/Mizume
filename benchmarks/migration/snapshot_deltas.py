"""Compare full snapshots and node deltas after a series of validated local edits."""
from argparse import ArgumentParser
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
from platform import machine, system
import sqlite3
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from benchmarks.migration.concurrent_git import git
from benchmarks.migration.snapshot_authority import GitAuthority, SqliteAuthority, edit_from
from benchmarks.migration.test_release_probe import initialized_executable
from benchmarks.native.graph_memory import seed
from benchmarks.recovery.literal_repair_replay import call


PAGE_SIZE = 1024

CHAIN = """
WITH RECURSIVE history(digest, depth) AS (
    SELECT ?, 0
    UNION ALL
    SELECT snapshot.parent, history.depth + 1
      FROM history JOIN snapshot USING(digest)
     WHERE snapshot.parent IS NOT NULL
)
"""
POINT = """
    SELECT delta.node FROM history CROSS JOIN delta
     WHERE delta.digest = history.digest AND delta.id = ?
     ORDER BY history.depth LIMIT 1
"""


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


class DeltaAuthority(SqliteAuthority):
    def __init__(self, root):
        root.mkdir()
        self.path = root / "snapshots.sqlite3"
        with closing(self.connect()) as db:
            db.executescript("""
                PRAGMA journal_mode = WAL;
                CREATE TABLE snapshot (
                    digest TEXT PRIMARY KEY,
                    parent TEXT REFERENCES snapshot(digest),
                    metadata BLOB NOT NULL
                );
                CREATE TABLE delta (
                    digest TEXT NOT NULL REFERENCES snapshot(digest),
                    id INTEGER NOT NULL,
                    node BLOB,
                    PRIMARY KEY(digest, id)
                ) WITHOUT ROWID;
                CREATE TABLE ref (name TEXT PRIMARY KEY, digest TEXT REFERENCES snapshot(digest));
                INSERT INTO ref(name, digest) VALUES ('current', NULL);
            """)

    def put_delta(self, digest, parent, metadata, changes):
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO snapshot VALUES (?, ?, ?)", (digest, parent, metadata))
            db.executemany("INSERT INTO delta VALUES (?, ?, ?)",
                           ((digest, identifier, node) for identifier, node in changes))
            db.commit()

    def node(self, digest, node_id):
        with closing(self.connect()) as db:
            row = db.execute(CHAIN + POINT, (digest, node_id)).fetchone()
            return None if row is None or row[0] is None else json.loads(row[0])

    def materialize(self, digest):
        with closing(self.connect()) as db:
            header = json.loads(db.execute("SELECT metadata FROM snapshot WHERE digest=?",
                                           (digest,)).fetchone()[0])
            ancestors = db.execute(CHAIN + "SELECT digest FROM history ORDER BY depth DESC",
                                   (digest,)).fetchall()
            nodes = {}
            for (ancestor,) in ancestors:
                for identifier, body in db.execute("SELECT id,node FROM delta WHERE digest=?", (ancestor,)):
                    if body is None:
                        nodes.pop(identifier, None)
                    else:
                        nodes[identifier] = json.loads(body)
        header["nodes"] = {str(identifier): nodes[identifier] for identifier in sorted(nodes)}
        return header

    def snapshot(self, digest):
        return (json.dumps(self.materialize(digest), ensure_ascii=False, indent=2) + "\n").encode()


class FullAuthority(SqliteAuthority):
    def __init__(self, root, *, binary_json=False):
        super().__init__(root)
        self.binary_json = binary_json

    def store(self, digest, data):
        with closing(self.connect()) as db:
            if self.binary_json:
                db.execute("INSERT INTO snapshot VALUES (?, jsonb(?))", (digest, data.decode()))
            else:
                db.execute("INSERT INTO snapshot VALUES (?, ?)", (digest, data))

    def node(self, digest, node_id):
        path = f'$.nodes."{node_id}"'
        query = ("SELECT json_extract(data, ?) FROM snapshot WHERE digest=?" if self.binary_json
                 else "SELECT json_extract(CAST(data AS TEXT), ?) FROM snapshot WHERE digest=?")
        with closing(self.connect()) as db:
            value = db.execute(query, (path, digest)).fetchone()[0]
        return None if value is None else json.loads(value)

    def snapshot(self, digest):
        if not self.binary_json:
            return super().snapshot(digest)
        with closing(self.connect()) as db:
            return db.execute("SELECT json(data) FROM snapshot WHERE digest=?", (digest,)).fetchone()[0].encode()

    def materialize(self, digest):
        return json.loads(self.snapshot(digest))


class PageAuthority(SqliteAuthority):
    def __init__(self, root):
        root.mkdir()
        self.path = root / "snapshots.sqlite3"
        with closing(self.connect()) as db:
            db.executescript("""
                PRAGMA journal_mode = WAL;
                CREATE TABLE page (digest TEXT PRIMARY KEY, data BLOB NOT NULL) WITHOUT ROWID;
                CREATE TABLE snapshot (digest TEXT PRIMARY KEY, data BLOB NOT NULL) WITHOUT ROWID;
                CREATE TABLE ref (name TEXT PRIMARY KEY, digest TEXT REFERENCES snapshot(digest));
                INSERT INTO ref(name, digest) VALUES ('current', NULL);
            """)

    @staticmethod
    def _read(db, statement, digest):
        row = db.execute(statement, (digest,)).fetchone()
        if row is None or sha256(row[0]).hexdigest() != digest:
            raise ValueError("missing or corrupt immutable object")
        return json.loads(row[0])

    def _manifest(self, db, digest):
        return self._read(db, "SELECT data FROM snapshot WHERE digest=?", digest)

    def _page(self, db, digest):
        return self._read(db, "SELECT data FROM page WHERE digest=?", digest)

    def edit(self, parent, metadata, changes):
        groups = {}
        for identifier, node in changes:
            groups.setdefault(str(identifier // PAGE_SIZE), []).append((str(identifier), node))
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            pages = {} if parent is None else self._manifest(db, parent)["pages"]
            for number, edits in groups.items():
                body = self._page(db, pages[number]) if number in pages else {}
                for identifier, node in edits:
                    if node is None:
                        body.pop(identifier, None)
                    else:
                        body[identifier] = json.loads(node)
                if body:
                    encoded = compact(dict(sorted(body.items(), key=lambda item: int(item[0]))))
                    digest = sha256(encoded).hexdigest()
                    db.execute("INSERT OR IGNORE INTO page VALUES (?, ?)", (digest, encoded))
                    pages[number] = digest
                else:
                    pages.pop(number)
            manifest = compact(dict(parent=parent, header=json.loads(metadata),
                                    pages=dict(sorted(pages.items(), key=lambda item: int(item[0])))))
            digest = sha256(manifest).hexdigest()
            db.execute("INSERT OR IGNORE INTO snapshot VALUES (?, ?)", (digest, manifest))
            db.commit()
        return digest

    def node(self, digest, identifier):
        with closing(self.connect()) as db:
            page = self._manifest(db, digest)["pages"].get(str(identifier // PAGE_SIZE))
            return None if page is None else self._page(db, page).get(str(identifier))

    def materialize(self, digest):
        with closing(self.connect()) as db:
            manifest = self._manifest(db, digest)
            graph = manifest["header"]
            graph["nodes"] = {}
            for page in manifest["pages"].values():
                graph["nodes"].update(self._page(db, page))
            return graph

    def snapshot(self, digest):
        return (json.dumps(self.materialize(digest), ensure_ascii=False, indent=2) + "\n").encode()


def parsed(graph):
    header = json.loads(graph)
    assert header["format"] == 1
    nodes = header["nodes"]
    header["nodes"] = None
    return sha256(graph).hexdigest(), compact(header), nodes


def revisions(binary, folder, count, steps, *, pages_per_edit=1):
    original, last = seed(binary, folder, count, 1)
    project = folder / "graph.spg.json"
    changes = []
    base_hash, metadata, nodes = parsed(original)
    base_nodes = [(int(identifier), compact(body)) for identifier, body in nodes.items()]
    targets = [last]
    if pages_per_edit > 1:
        by_page = {}
        for key, node in nodes.items():
            if node["kind"] == "i32":
                by_page[int(key) // PAGE_SIZE] = int(key)
        choices = sorted(by_page.values())
        if pages_per_edit > len(choices):
            raise ValueError(f"the input has only {len(choices)} populated pages with integers")
        targets = [choices[index * (len(choices) - 1) // (pages_per_edit - 1)]
                   for index in range(pages_per_edit)]
        assert targets[-1] == last
    for index in range(steps):
        expected = {"kind": "i32", "value": -(index + 1)}
        reply, report = call(binary, project, "apply", {
            "revision": index + 1,
            "edits": [{"op":"replace", "id":identifier, "node":expected} for identifier in targets],
        })
        assert not reply["isError"], report
        contents = project.read_bytes()
        digest, next_metadata, current = parsed(contents)
        for identifier in targets:
            assert current[str(identifier)] == expected
            nodes[str(identifier)] = expected
        assert current == nodes
        changes.append((digest, next_metadata, [(id, compact(expected)) for id in targets], contents))
    return (base_hash, metadata, base_nodes, original), changes, last


def compare(root, initial, changes, node, *, binary=None):
    delta = DeltaAuthority(root / "delta")
    full = FullAuthority(root / "full")
    jsonb = FullAuthority(root / "jsonb", binary_json=True)
    start, metadata, base_nodes, base_bytes = initial
    delta.put_delta(start, None, metadata, base_nodes)
    for store in (full, jsonb):
        store.store(start, base_bytes)
    stores = {"full": full, "jsonb": jsonb, "delta": delta}
    page_roots = {}
    if binary is not None:
        pages = PageAuthority(root / "pages")
        page_roots[start] = pages.edit(None, metadata, base_nodes)
        stores["pages"] = pages
    for label, store in stores.items():
        assert store.compare_and_set(None, page_roots[start] if label == "pages" else start)
    parent = start
    write = {label: [] for label in stores}
    for index, (digest, metadata, changed, contents) in enumerate(changes):
        order = list(stores)
        order = order[index % len(order):] + order[:index % len(order)]
        for label in order:
            store = stores[label]
            start_ns = perf_counter_ns()
            if label == "pages":
                page_roots[digest] = store.edit(page_roots[parent], metadata, changed)
                assert store.compare_and_set(page_roots[parent], page_roots[digest])
            else:
                if label == "delta":
                    delta.put_delta(digest, parent, metadata, changed)
                else:
                    store.store(digest, contents)
                assert store.compare_and_set(parent, digest)
            write[label].append((perf_counter_ns() - start_ns) / 1e6)
        parent = digest
    read = {}
    for index in (0, len(changes)//2, len(changes)-1):
        digest, _, expected, contents = changes[index]
        assert delta.snapshot(digest) == full.snapshot(digest) == contents
        expected_graph = json.loads(contents)
        assert json.loads(jsonb.snapshot(digest)) == expected_graph
        if page_roots:
            assert stores["pages"].snapshot(page_roots[digest]) == contents
        samples = {label: dict(single=[], materialized=[]) for label in stores}
        for _ in range(5):
            for label, store in stores.items():
                revision = page_roots[digest] if label == "pages" else digest
                start_ns = perf_counter_ns()
                value = store.node(revision, node)
                samples[label]["single"].append((perf_counter_ns() - start_ns)/1e6)
                start_ns = perf_counter_ns()
                snapshot = store.materialize(revision)
                samples[label]["materialized"].append((perf_counter_ns() - start_ns)/1e6)
                assert value == json.loads(dict(expected)[node])
                assert snapshot == expected_graph
        read[str(index+1)] = samples
    with closing(delta.connect()) as db:
        plan = [row[3] for row in db.execute("EXPLAIN QUERY PLAN " + CHAIN + POINT, (parent, node))]
    result = dict(write_ms=write, read_ms=read, delta_point_query_plan=plan,
                  storage_bytes={name: store.path.stat().st_size for name, store in stores.items()})
    if page_roots:
        for digest, _, _, contents in changes:
            assert stores["pages"].snapshot(page_roots[digest]) == contents
        result["page_controls"] = check_page_integrity(binary, root, stores["pages"],
                                                        list(page_roots.values()), node)
    return result


def check_page_integrity(binary, root, store, versions, identifier):
    parent, current = versions[-2:]
    graph = root / "restored.spg.json"
    graph.write_bytes(store.snapshot(current))
    rpc, report = call(binary, graph, "verify", {"strict": True})
    assert not rpc["isError"], report
    graph.write_bytes(store.snapshot(parent))
    saved = json.loads(graph.read_bytes())
    deleted, = (int(key) for key, node in saved["nodes"].items() if node["kind"] == "requirement")
    rpc, report = call(binary, graph, "apply", {"revision": saved["revision"], "edits":[
        {"op":"set_requirement_retained", "id":deleted, "retained":False},
        {"op":"remove", "id":deleted}]})
    assert not rpc["isError"], report
    removed = graph.read_bytes()
    _, fields, _ = parsed(removed)
    branch = store.edit(parent, fields, [(deleted, None)])
    assert store.snapshot(branch) == removed
    assert not store.compare_and_set(parent, branch)
    assert store.current() == current
    assert store.node(branch, deleted) is None and store.node(parent, deleted) is not None
    assert store.compare_and_set(current, parent)
    assert store.current() == parent
    with closing(store.connect()) as db:
        manifest = store._manifest(db, current)
        page = manifest["pages"][str(identifier // PAGE_SIZE)]
        db.execute("UPDATE page SET data=? WHERE digest=?", (b"{}", page))
    try:
        store.node(current, identifier)
    except ValueError:
        pass
    else:
        raise AssertionError("corrupt page served a result")
    with closing(store.connect()) as db:
        db.execute("UPDATE snapshot SET data=? WHERE digest=?", (b"{}", current))
    try:
        store.node(current, identifier)
    except ValueError:
        pass
    else:
        raise AssertionError("corrupt manifest served a result")
    return dict(verified_restored_snapshot=True, stale_rejected=True, tombstone_preserved=True, parent_recovered=True,
                corrupt_manifest_rejected=True, corrupt_page_rejected=True)


def branch_recovery(binary, root):
    root.mkdir()
    project = initialized_executable(binary, root)
    base = edit_from(binary, project.read_bytes(), root / "base", name="Example", pin=False)
    data = json.loads(base)
    node = next(int(identifier) for identifier, body in data["nodes"].items()
                if body["kind"] == "requirement" and body["statement"] == "Example")
    project.write_bytes(base)
    reply, result = call(binary, project, "apply", {
        "revision": data["revision"],
        "edits": [{"op": "set_requirement_retained", "id": node, "retained": False},
                  {"op": "remove", "id": node}],
    })
    assert not reply["isError"], result
    removed = project.read_bytes()
    added = edit_from(binary, base, root / "added", name="Second example", pin=False)
    authority = DeltaAuthority(root / "store")
    parent, metadata, nodes = parsed(base)
    authority.put_delta(parent, None, metadata,
                        [(int(key), compact(body)) for key, body in nodes.items()])
    assert authority.compare_and_set(None, parent)
    branches = []
    for snapshot in (removed, added):
        digest, metadata, current = parsed(snapshot)
        changed = [(int(key), compact(current[key]) if key in current else None)
                   for key in sorted(nodes.keys() | current.keys()) if nodes.get(key) != current.get(key)]
        assert len(changed) == 1
        authority.put_delta(digest, parent, metadata, changed)
        branches.append(digest)
    deleted, retained = branches
    assert authority.compare_and_set(parent, deleted)
    assert not authority.compare_and_set(parent, retained)
    assert authority.node(deleted, node) is None
    assert authority.node(retained, node) == nodes[str(node)]
    assert authority.snapshot(deleted) == removed
    assert authority.snapshot(retained) == added
    assert authority.snapshot(parent) == base
    assert authority.compare_and_set(deleted, parent)
    assert authority.current() == parent
    return dict(deletion_shadows_ancestor=True, rejected_branch_recoverable=True, restored_parent=True)


def pack_history(root, initial, changes):
    authority = GitAuthority(root)
    blobs = [initial[-1], *(row[-1] for row in changes)]
    identifiers = [authority.put(blob) for blob in blobs]

    def size():
        return sum(path.stat().st_size for path in (root/"objects").rglob("*") if path.is_file())

    loose = size()
    started = perf_counter_ns()
    git(root, "gc", "--quiet")
    packed_ms = (perf_counter_ns() - started)/1e6
    packed = size()
    for identifier, blob in zip(identifiers, blobs, strict=True):
        assert authority.snapshot(identifier) == blob
    return dict(loose_bytes=loose, packed_bytes=packed, pack_ms=packed_ms)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--functions", type=int, default=20_000)
    parser.add_argument("--steps", type=int, default=12)
    parser.add_argument("--pages-per-edit", type=int,
                        help="Compare content-addressed pages, changing this many pages in each edit.")
    args = parser.parse_args()
    if args.functions < 1 or args.steps < 3:
        parser.error("provide positive functions and at least three revisions")
    if args.pages_per_edit is not None and not 1 <= args.pages_per_edit <= 256:
        parser.error("provide between 1 and 256 pages per edit")
    binary = args.binary.resolve()
    with TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        initial, changes, node = revisions(binary, root / "source", args.functions, args.steps,
                                           pages_per_edit=args.pages_per_edit or 1)
        stats = compare(root, initial, changes, node, binary=binary if args.pages_per_edit else None)
        if args.pages_per_edit:
            stats["pages_per_edit"] = args.pages_per_edit
            stats["binary_sha256"] = sha256(binary.read_bytes()).hexdigest()
        stats["git_objects"] = pack_history(root / "git", initial, changes)
        stats["branch_recovery"] = branch_recovery(args.binary.resolve(), root / "branches")
    print(json.dumps(dict(host=f"{system()} {machine()}", sqlite=sqlite3.sqlite_version,
                          functions=args.functions, steps=args.steps, initial_bytes=len(initial[-1]), **stats),
                     indent=2))


if __name__ == "__main__":
    main()
