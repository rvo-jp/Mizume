"""Construct equivalent signed SQLite readers using structural operations."""
from hashlib import file_digest
import json
import os
from pathlib import Path
from subprocess import run
import sys

from benchmarks.support import GraphEdits, call

def make_cli(binary, directory, pin, variant, *, type_mismatch=False):
    e=GraphEdits()
    n, read, i32, op = e.node, e.read, e.integer, e.binary
    block=lambda *statements: n("block", statements=list(statements))
    size=lambda value: n("size", value=str(value) if value > (1<<53)-1 else value)
    archive={"dependency": n("native_archive", name="ledger", sha256=pin)}
    db=n("c_resource", c_tag="sqlite3", acquire="mz_ledger_open", acquire_params=["const_char_bytes"],
         release="sqlite3_close", release_returns="i32", require_release_result=True, archive=archive)
    statement=n("c_resource", c_tag="sqlite3_stmt", acquire="mz_ledger_prepare", acquire_params=["i32"],
                acquire_borrow={"resource":db}, release="sqlite3_finalize", release_returns="i32",
                require_release_result=True, archive=archive)

    def native(symbol, params, returns="i32"):
        return n("c_import", symbol=symbol, signature={"params":params, "returns":returns},
                 borrow={"resource":statement,"argument":0})
    native_type=native("sqlite3_column_type", ["i32"])
    native_value = {
        "bytes": ("mz_ledger_value_bytes", ["mutable_u8_bytes"], "i32"),
        "opaque": ("mz_ledger_render", ["mutable_char_bytes"], "i32"),
        "typed": ("mz_ledger_value_i64", [], "i64"),
    }[variant]
    native_value = native(*native_value)

    path=n("parameter", name="database", ty="byte_view")
    row=n("parameter", name="row", ty="i32")
    result=n("let", name="status", ty="i32", value=i32(74))
    db_close=n("let", name="db_close", ty="i32", value=i32(0))
    stmt_close=n("let", name="stmt_close", ty="i32", value=i32(0))
    db_body, stmt_body = block(), block()
    db_scope=n("with_c_resource", resource=db, args=[read(path)], body=db_body,
               on_unavailable=block(), release_result=db_close)
    stmt_scope=n("with_c_resource", resource=statement, acquire_scope=db_scope, args=[read(row)],
                 body=stmt_body, on_unavailable=block(), release_result=stmt_close)

    def invoke(import_id, *args):
        return n("unsafe_c_call", **{"import":import_id}, scope=stmt_scope, args=list(args))
    def replace_block(id, *statements):
        e.requests.append({"op":"replace","id":id,"node":{"kind":"block","statements":list(statements)}})
    def assign(binding, value):
        return n("set", binding=binding, value=value)
    def select(condition, when_true, when_false):
        return n("if", condition=condition, then_block=when_true, else_block=when_false)

    if variant == "typed":
        word = n("let", name="cents", ty="i64", value=n("i64", value="0"))
        prepare = [word]
        read_word = [assign(word, invoke(native_value)), assign(result, i32(0))]
    else:
        word = n("byte_buffer", name="word")
        width = 8 if variant == "bytes" else 22
        initialize = n("append_repeated_byte", buffer=word, value=i32(0), count=i32(width))
        prepare = [word, initialize]
        out = n("buffer_view", buffer=word, writable=True)
        if variant == "bytes":
            read_word = [assign(result, invoke(native_value, out))]
        else:
            length = n("let", name="rendered_length", ty="i32", value=invoke(native_value, out))
            truncate = n("truncate_bytes", buffer=word, length=n("size_from_u32", value=read(length)))
            read_word = [length, select(op("less_than", i32(0), read(length)),
                                       block(truncate, assign(result, i32(0))), block())]
    valid=op("equal",invoke(native_type,i32(0)),i32(1))
    replace_block(stmt_body, select(valid,block(*read_word),block(assign(result,i32(65)))))
    replace_block(db_body, stmt_scope)
    released=op("and",op("equal",read(db_close),i32(0)),op("equal",read(stmt_close),i32(0)))
    close_result=select(released,block(),block(assign(result,i32(74))))
    success=op("equal",read(result),i32(0))

    if variant == "opaque":
        output = [n("write_stream", buffer=word, stream="stdout")]
    else:
        shown = n("byte_buffer", name="shown")
        if variant == "typed":
            output = [shown, n("append_size" if type_mismatch else "append_i64",
                               buffer=shown, value=read(word))]
        else:
            def half(offset):
                view = n("buffer_view", buffer=word)
                part = n("view_u32_le", view=view, index=size(offset), on_short=0)
                return n("size_from_u32", value=part)

            bits = op("size_add", half(0), op("size_multiply", half(4), size(1 << 32)))
            raw = n("let", name="signed_bits", ty="size", value=bits)
            magnitude = n("let", name="magnitude", ty="size", value=read(raw))
            minus = n("append_text", buffer=shown, text="-")
            negative = op("size_less_than", size((1 << 63) - 1), read(raw))
            absolute = assign(magnitude, op("size_subtract", size(0), read(raw)))
            adjust = select(negative, block(minus, absolute), block())
            number = n("append_size", buffer=shown, value=read(magnitude))
            output = [raw, magnitude, shown, adjust, number]
        output.append(n("append_text", buffer=shown, text="\n"))
        output.append(n("write_stream", buffer=shown, stream="stdout"))
    render = select(success, block(*output), block())
    body = block(result, db_close, stmt_close, *prepare, db_scope, close_result, render)
    entry=n("function", name="ledger_read", params=[path,row], body=body, returns="i32", result=read(result))
    n("command_line",entry=entry,help="usage: ledger-read PATH ROW\n")
    e.requests.append({"op":"set_entry","entry":entry})

    fixture=list((directory.parent/"ledger.sqlite").read_bytes())
    for number, exit_status, stdout in ((1,0,"10388978646\n"), (2,0,"-800\n"), (9,65,"")):
        n("requirement", statement="Read only a member with the INTEGER storage class", targets=[entry],
          retained=True, argv=["ledger.sqlite", str(number)], exit_code=exit_status,
          streams={"stdout":stdout,"stderr":""}, files={"setup":{"ledger.sqlite":fixture}})
    graph=directory/"ledger.spg.json"
    reply, receipt=call(binary,graph,"deliver",{"revision":0,"edits":e.requests[1:],"output":"ledger-read"})
    if type_mismatch:
        assert reply["isError"] and "type_mismatch" in str(receipt), receipt
        assert not graph.exists() and not (directory / "ledger-read").exists()
        return None, receipt
    if reply["isError"]:
        raise ValueError(receipt)
    return graph, receipt

def verify(binary, ledger, control):
    with ledger.open("rb") as source:
        before=file_digest(source,"sha256").hexdigest()
    results={}
    for row,line in enumerate(control.read_text().splitlines(),1):
        name, kind, value, *_ = line.split("\t")
        probe=run([binary,ledger,str(row)],capture_output=True,env={"PATH":""},timeout=10)
        expected=(0,(value+"\n").encode()) if kind=="1" else (65,b"")
        assert (probe.returncode, probe.stdout) == expected and not probe.stderr, (name, probe)
        results[name]=dict(status=probe.returncode,stdout=probe.stdout.decode().strip())
    with ledger.open("rb") as source:
        assert before==file_digest(source,"sha256").hexdigest()
    return results

if __name__=="__main__":
    binary, root = Path(sys.argv[1]).resolve(),Path(sys.argv[2]).resolve()
    variant = sys.argv[3] if len(sys.argv) > 3 else "bytes"
    directory = root / ("rejected" if variant == "mismatch" else variant)
    directory.mkdir(exist_ok=True)
    os.environ["MIZUME_NATIVE_ARCHIVES"]=str(root/"archives")
    graph, receipt = make_cli(binary, directory, (root / "ledger.pin").read_text().strip(),
                               "typed" if variant == "mismatch" else variant,
                               type_mismatch=variant == "mismatch")
    if variant == "mismatch":
        print(json.dumps(receipt))
        sys.exit(0)
    (root / f"{variant}-receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    results=verify(directory/"ledger-read",root/"ledger.sqlite",root / "control.tsv")
    print(json.dumps(dict(nodes=len(json.loads(graph.read_bytes())["nodes"]),observed=results),indent=2))
