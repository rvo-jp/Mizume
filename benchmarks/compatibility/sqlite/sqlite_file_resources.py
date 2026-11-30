"""Open a caller-selected SQLite shape index and verify it with a native CLI."""

from argparse import ArgumentParser
from contextlib import closing
import csv
from hashlib import sha256
import json
from io import TextIOWrapper
import os
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from benchmarks.compatibility.sqlite.sqlite_prepare_scope import NEW, pinned_archive_for_fixture
from benchmarks.compatibility.zlib.zlib_count_contract import command
from benchmarks.support import GraphEdits, call


FIXTURE = Path(__file__).with_name("sqlite_file_resources_fixture.c")
QUERY = "SELECT EXISTS (SELECT 1 FROM shape_points GROUP BY shape_id HAVING count(*) < 2)"
HELP = "Usage: shape-index-check DATABASE\n"
UNAVAILABLE = "Cannot open and query the shape index\n"
CASES = (
    ("complete.db", b"complete\n", b"", 0),
    ("short.db", b"", b"Found a shape with fewer than two points\n", 1),
    ("missing.db", b"", UNAVAILABLE.encode(), 65),
    ("corrupt.db", b"", UNAVAILABLE.encode(), 65),
    ("empty.db", b"complete\n", b"", 0),
    (":memory:", b"", UNAVAILABLE.encode(), 65),
)


def prepare_index(path, rows):
    with closing(sqlite3.connect(path)) as database, database:
        # Send the fixture to the checking program in rollback-journal mode.
        database.execute("CREATE TABLE shape_points(shape_id TEXT NOT NULL, "
                         "ordinal INTEGER NOT NULL, PRIMARY KEY(shape_id, ordinal))")
        database.executemany("INSERT INTO shape_points VALUES (?, ?)", rows)
    return path.read_bytes()


def graph_for_check(binary, graph, archive, setup):
    edits = GraphEdits()
    def block(*statements):
        return edits.node("block", statements=statements)

    dependency = edits.node("native_archive", name="sqlite", sha256=archive.stem)
    asset = {"dependency": dependency}
    database = edits.node("c_resource", c_tag="sqlite3", acquire="open_shape_index",
                          acquire_params=["const_char_bytes"], release="sqlite3_close_v2",
                          release_returns="i32", archive=asset)
    prepare = edits.node(
        "c_resource", c_tag="sqlite3_stmt", acquire="prepare_shape_check",
        acquire_params=["const_char_bytes", "i32"],
        acquire_borrow={"resource": database, "argument": 1}, release="sqlite3_finalize",
        release_returns="i32", archive=asset,
    )
    step = edits.node("c_import", symbol="sqlite3_step", borrow={"resource": prepare, "argument": 0},
                      signature={"params": [], "returns": "i32"})
    column = edits.node("c_import", symbol="sqlite3_column_int",
                        borrow={"resource": prepare, "argument": 0},
                        signature={"params": ["i32"], "returns": "i32"})
    path = edits.node("parameter", name="database", ty="byte_view")
    query = edits.node("byte_buffer", name="query")
    sql = edits.node("append_text", buffer=query, text=QUERY)
    sql_view = edits.node("buffer_view", buffer=query)
    status = edits.node("let", name="status", ty="i32", value=edits.integer(65))
    db_scope = edits.node("with_c_resource", resource=database, args=[edits.read(path)],
                          body=0, on_unavailable=block())
    statement = edits.node("with_c_resource", resource=prepare, acquire_scope=db_scope,
                           args=[sql_view, edits.integer(0)], body=0, on_unavailable=block())
    row = edits.node("unsafe_c_call", scope=statement, args=[], **{"import": step})
    value = edits.node("unsafe_c_call", scope=statement, args=[edits.integer(0)], **{"import": column})
    read = edits.node("if", condition=edits.binary("equal", row, edits.integer(100)),
                      then_block=block(edits.node("set", binding=status, value=value)),
                      else_block=block())
    edits.requests[db_scope]["node"]["body"] = block(query, sql, statement)
    edits.requests[statement]["node"]["body"] = block(read)

    def report(name, message, stream):
        buffer = edits.node("byte_buffer", name=name)
        append = edits.node("append_text", buffer=buffer, text=message.decode())
        return block(buffer, append, edits.node("write_stream", buffer=buffer, stream=stream))

    invalid = edits.node(
        "if", condition=edits.binary("equal", edits.read(status), edits.integer(1)),
        then_block=report("short_result", CASES[1][2], "stderr"),
        else_block=report("failed_result", UNAVAILABLE.encode(), "stderr"),
    )
    display = edits.node(
        "if", condition=edits.binary("equal", edits.read(status), edits.integer(0)),
        then_block=report("success_result", CASES[0][1], "stdout"), else_block=block(invalid),
    )
    entry = edits.node("function", name="check_shape_index", params=[path], returns="i32",
                       body=block(status, db_scope, display), result=edits.read(status))
    edits.requests.append({"op": "set_entry", "entry": entry})
    edits.node("command_line", entry=entry, help=HELP)
    for name, stdout, stderr, code in CASES:
        original = list(setup[name]) if name in setup else None
        files = {"expect": {name: original}} if name != ":memory:" else {}
        if original is not None:
            files["setup"] = {name: original}
        edits.node("requirement", statement=f"Preserve handling of {name}", targets=[entry],
                   retained=True, argv=[name], exit_code=code, files=files,
                   streams={"stdout": stdout.decode(), "stderr": stderr.decode()})
    edits.commit(binary, graph)
    return database, prepare, sql, edits


def observed(executable, arguments, root):
    completed = subprocess.run(
        [executable, *arguments], cwd=root, capture_output=True, check=False, timeout=10,
    )
    return completed.stdout, completed.stderr, completed.returncode


def check_actual_feed(executable, root, shape_archive):
    with ZipFile(shape_archive) as feed, TextIOWrapper(feed.open("shapes.txt"), encoding="utf-8-sig") as shapes:
        rows = [(row["shape_id"], int(row["shape_pt_sequence"])) for row in csv.DictReader(shapes)]
    counts = {}
    for shape, _ in rows:
        counts[shape] = counts.get(shape, 0) + 1
    database = root / "current feed.db"
    before = sha256(prepare_index(database, rows)).digest()
    expect = CASES[1][1:] if any(count < 2 for count in counts.values()) else CASES[0][1:]
    if observed(executable, [str(database)], root) != expect or sha256(database.read_bytes()).digest() != before:
        raise ValueError("the actual feed did not match the independent CSV cardinality check")
    return {"rows": len(rows), "shapes": len(counts), "exit": expect[2]}


def compare(binary, sources, root, shape_archive):
    archive = pinned_archive_for_fixture(root, sources, FIXTURE)
    fixtures = {
        "complete.db": prepare_index(root / "complete.db", [("r", 1), ("r", 3), ("s", 0), ("s", 1)]),
        "short.db": prepare_index(root / "short.db", [("r", 3), ("s", 0), ("s", 1)]),
        "empty.db": prepare_index(root / "empty.db", []),
        "corrupt.db": b"not SQLite",
    }
    (root / "corrupt.db").write_bytes(fixtures["corrupt.db"])
    graph = root / "shape-index.spg.json"
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(root)}):
        database, prepare, sql, edits = graph_for_check(binary, graph, archive, fixtures)
        baseline = graph.read_bytes()
        output = "shape-index-check"
        release = dict(revision=1, output=output, receipt="summary")
        wrong_query = dict(op="replace", id=sql,
                           node=edits.requests[sql]["node"] | {"text": QUERY.replace("< 2", "<= 2")})
        mutable = edits.requests[database]["node"] | {"acquire_params": ["mutable_char_bytes"]}
        bad_order = edits.requests[prepare]["node"] | {"acquire_borrow": {"resource": database, "argument": 3}}
        failures = {}
        for name, changes, expected_code in (
            ("changed_query", [wrong_query], "acceptance_failed"),
            ("writable_acquisition", [dict(op="replace", id=database, node=mutable)], "invalid_c_resource"),
            ("bad_parent_position", [dict(op="replace", id=prepare, node=bad_order)], "invalid_c_acquire_borrow"),
        ):
            reply, result = call(binary, graph, "deliver", dict(release, edits=changes))
            codes = {item["code"] for item in result.get("diagnostics", ())}
            if not reply["isError"] or expected_code not in codes or graph.read_bytes() != baseline or (root / output).exists():
                raise ValueError(f"{name}: {result!r}")
            failures[name] = expected_code
        reply, result = call(binary, graph, "deliver", dict(release, edits=[]))
        if reply["isError"] or result["verified_requirements_count"] != len(CASES):
            raise ValueError(result)
        reply, result = call(binary, graph, "build", dict(artifact="c_import_header", output="imports.h"))
        if reply["isError"]:
            raise ValueError(result)
    for standard, language in (("c17", "c"), ("c++17", "c++")):
        command(["clang", "-x", language, "-std=" + standard, "-fsyntax-only", "-Werror",
                 "-I", root / NEW, "-include", root / "imports.h", FIXTURE], root)
    for name, *expected in CASES:
        if observed(root / output, [name], root) != tuple(expected):
            raise ValueError(f"published CLI disagreed on {name}")
        path = root / name
        if path.exists() != (name in fixtures) or (path.exists() and path.read_bytes() != fixtures[name]):
            raise ValueError(f"published CLI modified {name}")
    if observed(root / output, ["--help"], root) != (HELP.encode(), b"", 0):
        raise ValueError("published CLI help disagreed")
    report = {"verified": len(CASES), "mutations_rejected": failures, "c_headers": ["C17", "C++17"]}
    if shape_archive is not None:
        report["feed"] = check_actual_feed(root / output, root, shape_archive)
    return report


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--sqlite-sources", required=True, type=Path)
    parser.add_argument("--feed", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-sqlite-file-resources-") as directory:
        print(json.dumps(compare(args.binary.resolve(), args.sqlite_sources.resolve(), Path(directory), args.feed),
                         indent=2))


if __name__ == "__main__":
    main()
