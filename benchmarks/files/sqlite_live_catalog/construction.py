"""Publish a native WAL catalog updater using an approved SQLite archive."""

from argparse import ArgumentParser
from hashlib import sha256, sha3_256
import json
from os import environ
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.files.components import publish_component
from benchmarks.files.sqlite_live_catalog import contract
from benchmarks.files.sqlite_live_catalog.independent_sqlite import Library
from benchmarks.native.native_format import LINUX, library_name
from benchmarks.support import GraphEdits, ROOT, call


HERE = Path(__file__).resolve().parent
SQLITE_C_DIGEST = "e2b869d3003b33c942b7dd7063604fbc53553e1b66609570df39b9b7b558ee81"
SQLITE_HEADER_DIGEST = "15ef3f5dbc4a7a980f828fa0d1e473cee5a124e7bb77e9bc70fc0bfa3f9a2af8"


def native_library(work, source, *, pause_before_commit=False):
    work.mkdir(parents=True, exist_ok=True)
    core = source / "sqlite3.c"
    if any(sha3_256(path.read_bytes()).hexdigest() != expected for path, expected in (
        (core, SQLITE_C_DIGEST), (source / "sqlite3.h", SQLITE_HEADER_DIGEST),
    )):
        raise ValueError("SQLite source differs from the pinned release")
    compile_core = [
        "clang", "-std=c17", "-O2", "-fPIC", "-DSQLITE_THREADSAFE=1", "-DSQLITE_DQS=0",
        "-DSQLITE_OMIT_LOAD_EXTENSION", "-c", core, "-o", work / "sqlite3.o",
    ]
    run(compile_core, check=True)
    shared = work / library_name("approved-sqlite")
    run(["clang", "-shared" if LINUX else "-dynamiclib", work / "sqlite3.o",
         "-pthread", "-lm", "-o", shared], check=True)
    checkpoint = ["-DCATALOG_TEST_CHECKPOINT"] if pause_before_commit else []
    run(["clang", "-std=c17", "-O2", "-fPIC", "-Wall", "-Wextra", "-Werror", "-I", source, *checkpoint,
         "-c", HERE / "adapter.c", "-o", work / "adapter.o"], check=True)
    archive = work / "catalog.a"
    objects = (work / "adapter.o", work / "sqlite3.o")
    if LINUX:
        run(["ar", "rcsD", archive, *objects], check=True)
    else:
        run(["libtool", "-static", "-D", "-o", archive, *objects], check=True)
    digest = sha256(archive.read_bytes()).hexdigest()
    archive.replace(work / f"{digest}.a")
    return digest, shared


def retained_database(library):
    with TemporaryDirectory(prefix="mizume-catalog-fixture-") as temporary:
        path = Path(temporary) / "catalog.db"
        with Library(library).connect(path, create=True) as connection:
            assert connection.query("PRAGMA journal_mode=WAL") == [("wal",)]
            connection.query(contract.FORMAT)
            connection.query(contract.RECEIPT_SCHEMA)
            connection.query("INSERT INTO catalog_meta VALUES (1,'" + "a" * 64
                             + "','" + "b" * 64 + "','" + "c" * 64 + "')")
            connection.query("INSERT INTO stops VALUES (X'6F6C64',X'4F6C642073746F70')")
        return list(path.read_bytes())


def graph_component(compiler, archive, fixture, *, pause_before_commit=False):
    e = GraphEdits()
    n, r, i, b = e.node, e.read, e.integer, e.binary

    def block(*statements):
        return n("block", statements=list(statements))

    def branch(condition, yes, no=()):
        return n("if", condition=condition, then_block=block(*yes), else_block=block(*no))

    def size(value):
        return n("size", value=value)

    def param(name, ty):
        return n("parameter", name=name, ty=ty)

    def let(name, ty, value):
        return n("let", name=name, ty=ty, value=value)

    def change(binding, value):
        return n("set", binding=binding, value=value)

    def equal(left, right):
        return b("equal", left, right)

    def text(value):
        return n("byte_view_literal", bytes=list(value.encode()))

    def fn(name, arguments, ty, result, *body):
        return n("function", name=name, params=arguments, returns=ty, body=block(*body), result=result)

    def invoke(function, *args):
        return n("call", function=function, args=list(args))

    token = param("token", "byte_view")
    token_index = param("token_index", "size")
    canonical = let("canonical", "bool", b("size_equal", n("view_len", view=r(token)), size(64)))
    byte = n("view_byte", view=r(token), index=r(token_index))
    hex_class = n("i32_table", index=byte,
                  values=[int(value in b"0123456789abcdef") for value in range(103)], default=0)
    scan_token = n("for_range", index=token_index, start=size(0), end=size(64),
                   body=block(change(canonical, b("and", r(canonical), equal(hex_class, i(1))))))
    valid_token = fn("is_revision_token", [token], "bool", r(canonical),
                     canonical, branch(r(canonical), [scan_token]))

    digest_type, start, absorb_block, finish, word = range(6001, 6006)
    digest_argument = {"record": digest_type}
    reply, digest_pin = call(compiler, ROOT / "stdlib/sha256.spg.json", "overview",
                             dict(view="module_pin", module="sha256"))
    if reply["isError"]:
        raise ValueError(digest_pin)
    dependency = dict(
        module="sha256",
        source=dict(snapshot="sha256.spg.json", scope="module", sha256=digest_pin["sha256"]),
        bindings={
            str(digest_type): dict(kind="return_record", function="sha256_start"),
            **{str(id): dict(kind="function", name=name) for id, name in (
                (start, "sha256_start"), (absorb_block, "sha256_absorb_block"),
                (finish, "sha256_finish"), (word, "sha256_word"))},
        },
    )

    message = param("message", "byte_view")
    expected = param("expected", "byte_view")
    state = let("digest_state", digest_argument, invoke(start))
    length = let("message_bytes", "size", n("view_len", view=r(message)))
    whole = let("full_blocks", "size", b("size_shift_right", r(length), size(6)))
    index = param("block_index", "size")
    offset = let("offset", "size", b("size_multiply", r(index), size(64)))

    def absorb(lo, hi):
        view = n("view_slice", view=r(message), start=lo, end=hi)
        return change(state, invoke(absorb_block, r(state), view))

    each = n("for_range", index=index, start=size(0), end=r(whole),
             body=block(offset, absorb(r(offset), b("size_add", r(offset), size(64)))))
    remainder = let("tail_offset", "size", b("size_multiply", r(whole), size(64)))
    tail = branch(b("size_less_than", r(remainder), r(length)), [absorb(r(remainder), r(length))])
    result = let("completed_digest", digest_argument, invoke(finish, r(state)))
    hex_index = param("hex_index", "size")
    span = n("size_low_i32", value=b("size_shift_right", r(hex_index), size(3)))
    selected = invoke(word, r(result), span)
    bit = b("multiply", b("subtract", i(7), b("bit_and", n("size_low_i32", value=r(hex_index)), i(7))), i(4))
    nibble = b("bit_and", b("logical_shift_right", selected, bit), i(15))
    computed = n("i32_table", index=nibble, values=list(b"0123456789abcdef"), default=0)
    expected_byte = n("view_byte", view=r(expected), index=r(hex_index))
    matching = let("matching", "bool", b("size_equal", n("view_len", view=r(expected)), size(64)))
    verify_byte = change(matching, b("and", r(matching), equal(computed, expected_byte)))
    verify = n("for_range", index=hex_index, start=size(0), end=size(64), body=block(verify_byte))
    approved = fn("matches_approved_catalog", [message, expected], "bool", r(matching),
                  state, length, whole, each, remainder, tail, result, matching,
                  branch(r(matching), [verify]))

    archive_node = n("native_archive", name="SQLite catalog", sha256=archive)
    pinned = {"dependency": archive_node}
    database = n("c_resource", c_tag="sqlite3", acquire="open_catalog", acquire_params=["const_char_bytes"],
                 release="sqlite3_close_v2", release_returns="i32", require_release_result=True, archive=pinned)
    transaction = n("c_resource", c_tag="catalog_transaction", acquire="begin_catalog",
                    acquire_borrow={"resource": database}, release="end_catalog",
                    release_returns="i32", require_release_result=True, archive=pinned)
    statement = n("c_resource", c_tag="sqlite3_stmt", acquire="prepare_catalog",
                  acquire_borrow={"resource": transaction}, acquire_params=["const_char_bytes"],
                  release="sqlite3_finalize", release_returns="i32", require_release_result=True, archive=pinned)

    def foreign(symbol, resource, args=()):
        return n("c_import", symbol=symbol, signature=dict(params=args, returns="i32"),
                 borrow=dict(resource=resource, argument=0))

    begun = foreign("catalog_begin_status", transaction)
    execute = foreign("catalog_execute", transaction, ("const_char_bytes",))
    bind = foreign("catalog_bind", statement, ("i32", "const_char_bytes"))
    step = foreign("sqlite3_step", statement)

    def c(imported, scope, *args):
        return n("unsafe_c_call", scope=scope, args=list(args), **{"import": imported})

    db_path = param("database", "byte_view")
    request = param("request_id", "byte_view")
    old = param("current_sha256", "byte_view")
    fresh = param("new_sha256", "byte_view")
    input_path = param("approved_catalog", "path")
    status = let("status", "i32", i(0))
    close_database = let("close_database", "i32", i(0))
    close_transaction = let("close_transaction", "i32", i(0))
    finalize = let("finalize_statement", "i32", i(0))
    replayed = let("replayed", "bool", n("bool", value=False))
    document = n("byte_buffer", name="approved_catalog_bytes", source=r(input_path))

    def doc():
        return n("buffer_view", buffer=document)

    def okay():
        return equal(r(status), i(0))

    def fail(code):
        return change(status, i(code))

    db_scope = n("with_c_resource", resource=database, args=[r(db_path)], body=0,
                 release_result=close_database, on_unavailable=block(fail(74)))
    txn_scope = n("with_c_resource", resource=transaction, acquire_scope=db_scope,
                  body=0, release_result=close_transaction, on_unavailable=block(fail(66)))

    def prepare(label, sql, bindings, expected, rejected_status, on_match=()):
        scope_id = n("with_c_resource", resource=statement, acquire_scope=txn_scope,
                     args=[text(sql)], body=0, release_result=finalize, on_unavailable=block(fail(74)))
        operations = []
        for position, field in enumerate(bindings, 1):
            failed = equal(c(bind, scope_id, i(position), field), i(0))
            operations.append(branch(okay(), [branch(failed, [], [fail(74)])]))
        action = let(label + "_result", "i32", c(step, scope_id))
        if expected == 100:
            absent = [] if rejected_status is None else [fail(rejected_status)]
            rejected = branch(equal(r(action), i(101)), absent, [fail(74)])
        else:
            rejected = branch(equal(r(action), i(19)), [fail(rejected_status)], [fail(74)])
        operations.append(branch(okay(), [action, branch(equal(r(action), i(expected)), on_match, [rejected])]))
        e.requests[scope_id]["node"]["body"] = block(*operations)
        close_failed = equal(r(finalize), i(0))
        return branch(okay(), [scope_id,
                               branch(okay(), [branch(close_failed, [], [fail(74)])])])

    def receipt_args():
        return [r(request), r(old), r(fresh)]

    receipt = prepare("find_receipt", contract.FIND_RECEIPT, receipt_args(), 100, None,
                      [change(replayed, n("bool", value=True))])
    reused = prepare("find_conflict", contract.FIND_REQUEST, [r(request)], 100, None, [fail(76)])
    valid_json = prepare("inspect_document", contract.VERIFY_DOCUMENT, [doc()], 100, 65)
    current = prepare("select_current", contract.VERIFY_GENERATION, [r(old)], 100, 73)
    remove = branch(okay(), [branch(equal(c(execute, txn_scope, text(contract.REMOVE_OLD)), i(0)), [], [fail(74)])])
    insert = prepare("load_stops", contract.INSERT_ROWS, [doc()], 101, 65)
    metadata = prepare("save_revision", contract.UPDATE_GENERATION, [r(fresh), doc()], 101, 65)
    save_receipt = prepare("save_receipt", contract.SAVE_RECEIPT, receipt_args(), 101, 74)
    checked = prepare("verify_staged", contract.VERIFY_STAGED, [r(fresh), doc()], 100, 74)
    checked_receipt = prepare("verify_receipt", contract.FIND_RECEIPT, receipt_args(), 100, 74)
    commit = branch(okay(), [branch(equal(c(execute, txn_scope, text("COMMIT")), i(0)), [], [fail(74)])])
    before_commit = []
    if pause_before_commit:
        # This executable is generated solely to score process loss before COMMIT.
        pause = foreign("catalog_test_checkpoint", transaction)
        before_commit.append(branch(okay(), [branch(equal(c(pause, txn_scope), i(0)), [], [fail(74)])]))
    begin_code = let("begin_result", "i32", c(begun, txn_scope))
    busy = branch(equal(r(begin_code), i(5)), [fail(75)], [fail(74)])
    pending = branch(r(replayed), [], [reused, valid_json, current, remove, insert, metadata,
                                      save_receipt, checked, checked_receipt, *before_commit, commit])
    body = branch(equal(r(begin_code), i(0)), [receipt, pending], [busy])
    e.requests[txn_scope]["node"]["body"] = block(begin_code, body)
    e.requests[db_scope]["node"]["body"] = block(txn_scope)
    authentic = branch(invoke(approved, doc(), r(fresh)), [db_scope], [fail(65)])
    request_valid = b("and", invoke(valid_token, r(request)),
                      b("and", invoke(valid_token, r(old)), invoke(valid_token, r(fresh))))
    update = branch(request_valid, [document, authentic], [fail(64)])

    def output(name, contents, stream):
        buffer = n("byte_buffer", name=name)
        return [buffer, n("append_text", buffer=buffer, text=contents), n("write_stream", buffer=buffer, stream=stream)]

    def reject(code, diagnostic, fallback):
        message = json.dumps({"error": diagnostic}, separators=(",", ":")) + "\n"
        return branch(equal(r(status), i(code)), output("diagnostic", message, "stderr"), fallback)

    diagnostics = output("diagnostic", '{"error":"catalog_io"}\n', "stderr")
    for code, diagnostic in (
        (64, "invalid_catalog_request"), (65, "invalid_catalog"), (73, "stale_catalog_revision"),
        (75, "catalog_busy"), (76, "catalog_request_conflict"),
    ):
        diagnostics = [reject(code, diagnostic, diagnostics)]

    def io_ok():
        return b("and", equal(r(close_database), i(0)), equal(r(close_transaction), i(0)))

    note = branch(io_ok(), [], output("warning", '{"warning":"committed_cleanup_issue"}\n', "stderr"))
    cleanup = [fail(74), *output("rollback_diagnostic", '{"error":"catalog_cleanup"}\n', "stderr")]
    reported = branch(okay(), [*output("success", "applied\n", "stdout"), note],
                      [branch(io_ok(), diagnostics, cleanup)])
    entry = fn("update_catalog", [db_path,request,old,fresh,input_path], "i32", r(status),
               status, close_database, close_transaction, finalize, replayed, update, reported)
    n("command_line", entry=entry, help=contract.HELP)
    n("requirement", statement="Limit the approved input before accessing the catalog.",
      targets=[entry], retained=True,
      file_read_limits=[dict(parameter=input_path,scope="per_invocation",max_bytes=contract.MAX_DOCUMENT)])
    n("requirement", statement="Document the inputs.", targets=[entry], retained=True,
      argv=["--help"], exit_code=0, streams=dict(stdout=contract.HELP,stderr=""))
    source = {"archive_sha256":"d"*64,"member_sha256":"e"*64,"stops":[["new","New stop"]]}
    document_text = json.dumps(source,separators=(",",":")) + "\n"
    pin = sha256(document_text.encode()).hexdigest()
    n("requirement", statement="Reject a noncanonical request before opening either path.",
      targets=[entry], retained=True, argv=["missing.db","F"*64,"a"*64,pin,"missing.json"],
      exit_code=64, streams=dict(stdout="",stderr='{"error":"invalid_catalog_request"}\n'),
      files=dict(expect={"missing.db":None,"missing.json":None}))
    n("requirement", statement="Reject unapproved bytes before trying to open the database.",
      targets=[entry], retained=True, argv=["missing.db","1"*64,"a"*64,"0"*64,"source.json"],
      exit_code=65, streams=dict(stdout="",stderr='{"error":"invalid_catalog"}\n'),
      files=dict(setup={"source.json":document_text},expect={"missing.db":None}))
    n("requirement", statement="Keep the prior SQLite state on a stale generation.",
      targets=[entry], retained=True, argv=["stored.db","1"*64,"0"*64,pin,"source.json"],
      exit_code=73, streams=dict(stdout="",stderr='{"error":"stale_catalog_revision"}\n'),
      files=dict(setup={"stored.db":fixture,"source.json":document_text},expect={"stored.db":fixture}))
    if not pause_before_commit:
        n("requirement", statement="Apply one approved revision before reporting success.",
          targets=[entry], retained=True, argv=["stored.db","1"*64,"a"*64,pin,"source.json"],
          exit_code=0, streams=dict(stdout="applied\n",stderr=""),
          files=dict(setup={"stored.db":fixture,"source.json":document_text}))
    return dict(format=1, entry=entry, dependencies=[dependency],
                nodes={str(id):edit["node"] for id,edit in enumerate(e.requests[1:],1)})


def publish(compiler, work, source, *, pause_before_commit=False):
    work.mkdir(parents=True, exist_ok=True)
    archives = work / "archives"
    archive, shared = native_library(archives, source, pause_before_commit=pause_before_commit)
    component = work / "components/catalog-update/catalog.component.json"
    component.parent.mkdir(parents=True, exist_ok=True)
    spec = graph_component(compiler, archive, retained_database(shared), pause_before_commit=pause_before_commit)
    component.write_text(json.dumps(spec, indent=2) + "\n")
    graph = work / "catalog.spg.json"
    with patch.dict(environ, {"MIZUME_NATIVE_ARCHIVES": str(archives)}):
        receipt = publish_component(compiler, graph, component)
        reply, diagnostic = call(compiler, graph, "build", dict(artifact="c_import_header", output="imports.h"))
        assert not reply["isError"], diagnostic
    checkpoint = ["-DCATALOG_TEST_CHECKPOINT"] if pause_before_commit else []
    run(["clang", "-std=c17", "-Wall", "-Wextra", "-Werror", "-I", source, *checkpoint,
         "-include", work / "imports.h", "-fsyntax-only", HERE / "adapter.c"], check=True)
    return dict(archive_sha256=archive, sqlite_library_sha256=sha256(shared.read_bytes()).hexdigest(), receipt=receipt)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    resolve = lambda value: Path(value).resolve()
    parser.add_argument("compiler", type=resolve)
    parser.add_argument("work", type=resolve)
    parser.add_argument("sqlite_source", type=resolve)
    parser.add_argument("--pause-before-commit", action="store_true")
    args = parser.parse_args()
    print(json.dumps(publish(args.compiler,args.work,args.sqlite_source,pause_before_commit=args.pause_before_commit),indent=2))
