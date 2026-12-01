"""Publish the synchronous SPG consumer of a live SQLite catalog row."""

from argparse import ArgumentParser
import json
from pathlib import Path

from benchmarks.native.foreign_loan_binding.generate import generate
from benchmarks.native.native_format import library_name
from benchmarks.support import GraphEdits, call

HERE = Path(__file__).resolve().parent
SPANS = dict(stop_id=256, name=1024)
PRIME = 16777619
SEED = 2166136261


def fingerprint(key, name):
    state = SEED
    for data in (key, name):
        state = ((state ^ len(data)) * PRIME) & 0xffffffff
        for byte in data:
            state = ((state ^ byte) * PRIME) & 0xffffffff
    return (len(key) << 48) | (len(name) << 32) | state


def construct(compiler, graph, *, reverse=False):
    e = GraphEdits()
    n, r, i, b = e.node, e.read, e.integer, e.binary

    def size(value):
        return n("size", value=value)

    def block(*parts):
        return n("block", statements=list(parts))

    def width(binding):
        return n("view_len", view=r(binding))

    def narrow(value):
        return n("size_low_i32", value=value)

    def mix(state, value):
        return b("multiply", b("bit_xor", state, value), i(PRIME))

    data = n("parameter", name="bytes", ty="byte_view")
    seed = n("parameter", name="seed", ty="i32")
    hash_state = n("let", name="hash", ty="i32", value=mix(r(seed), narrow(width(data))))
    index = n("parameter", name="index", ty="size")
    step = n("set", binding=hash_state, value=mix(r(hash_state), n("view_byte", view=r(data), index=r(index))))
    scan = n("for_range", index=index, start=size(0), end=width(data), body=block(step))
    fold = n("function", name="mix_catalog_bytes", params=[data,seed], returns="i32",
             body=block(hash_state,scan), result=r(hash_state))

    params = {name:n("parameter",name=name,ty="byte_view") for name in SPANS}
    key,name = params.values()
    first = n("call", function=fold, args=[r(key),i(SEED-(1<<32))])
    second = n("call", function=fold, args=[r(name),first])
    bit_hash = n("size_from_u32",value=second)
    length1 = b("size_multiply",width(key),size(1<<48))
    length2 = b("size_multiply",width(name),size(1<<32))
    value = b("size_add",b("size_add",length1,length2),bit_hash)
    parameter_order = list(params.values())
    if reverse:
        parameter_order.reverse()
    entry = n("function",name="catalog_row_summary",params=parameter_order,returns="size",
              body=block(),result=value)
    export = n("c_export",symbol="catalog_row_summary",function=entry,signature=dict(
        params=["const_u8_bytes","const_u8_bytes"],returns="size"))
    n("module",name="stop_row",functions=[fold,entry],exports=[entry])
    for key,name in ((b"1",b"Park Street"),(b"X\0",b""),(b"2","Aéroport".encode())):
        arguments = [list(key),list(name)]
        if reverse:
            arguments.reverse()
        n("requirement",statement="Summarize both borrowed BLOBs including their exact lengths.",
          targets=[export],retained=True,inputs=arguments,
          expected_result={"size":str(fingerprint(key,name))})
    e.commit(compiler,graph)


def publish(compiler, work, *, reverse=False):
    work.mkdir(parents=True,exist_ok=True)
    graph = work/"row.spg.json"
    construct(compiler,graph,reverse=reverse)
    (work/"loan_ranges.h").write_bytes((HERE/"loan_ranges.h").read_bytes())
    for action, request in (
        ("build",dict(artifact="c_header",output="catalog_row.h")),
        ("deliver",dict(revision=1,edits=[],artifact="dylib",output=library_name("catalog-row"))),
    ):
        reply,out=call(compiler,graph,action,request)
        if reply["isError"]:
            raise ValueError(out)
    adapter = generate(compiler,graph,work/"catalog_loan.h","catalog_row_summary",SPANS)
    return dict(delivery=out,generated_adapter=adapter)


if __name__=="__main__":
    p=ArgumentParser(description=__doc__)
    p.add_argument("compiler",type=Path)
    p.add_argument("work",type=Path)
    p.add_argument("--reverse-same-typed-arguments",action="store_true")
    args=p.parse_args()
    print(json.dumps(publish(args.compiler.resolve(),args.work.resolve(),
                             reverse=args.reverse_same_typed_arguments),indent=2))
