"""Construct the Parquet batch loop and lifetime using the existing C resource ABI."""

from argparse import ArgumentParser
from enum import IntEnum
from hashlib import file_digest
import json
from os import environ
from pathlib import Path
from subprocess import run
from unittest.mock import patch

from benchmarks.native.native_format import LINUX, library_name
from benchmarks.native.foreign_loan_binding.generate import binding, generate
from benchmarks.native.parquet_zone_count.construction import (
    COUNTER_BYTES, MAX_BATCH, batch_edits, publish as publish_batches,
)
from benchmarks.support import call

HERE = Path(__file__).resolve().parent
SUMMARY_BYTES = 9


class Batch(IntEnum):
    BATCH = 1
    END = 2
    READ_FAILED = 3
    ZONE_INVALID = 4
    BATCH_INVALID = 5
    OVERFLOW = 6
    ROWS_EXCEEDED = 7


class Result(IntEnum):
    OUTPUT_INVALID = -1
    SOURCE_UNAVAILABLE = -2
    SCHEMA_INVALID = -3
    READING_FAILED = -4
    ZONE_FAILED = -5
    LAYOUT_FAILED = -6
    COUNT_OVERFLOW = -7
    ROWS_INCONSISTENT = -8
    CLOSE_FAILED = -9


def extend(e, digest):
    n, r, i, b = e.node, e.read, e.integer, e.binary

    def size(value):
        return n("size", value=value)

    def block(*statements):
        return n("block", statements=list(statements))

    def set_(target, value):
        return n("set", binding=target, value=value)

    def if_(condition, yes, no=()):
        return n("if", condition=condition, then_block=block(*yes), else_block=block(*no))

    def let(name, ty, value):
        return n("let", name=name, ty=ty, value=value)

    def narrow(value):
        return n("size_low_i32", value=value)

    binding = n("native_archive", name="Arrow C Stream bridge", sha256=digest)
    source = n("c_resource", c_tag="mz_parquet_source", acquire="mz_stream_open",
               acquire_params=["const_u8_bytes"], release="mz_stream_close", release_returns="i32",
               require_release_result=True, archive={"dependency":binding})

    def foreign(symbol, result, *params):
        return n("c_import", symbol=symbol, signature=dict(params=list(params), returns=result),
                 borrow={"resource":source, "argument":0})

    schema = foreign("mz_stream_schema", "i32")
    advance = foreign("mz_stream_next", "size", "size", "size")
    context = n("parameter", name="host_context", ty="byte_view")
    expected = n("parameter", name="expected_rows", ty="size")
    summary = n("parameter", name="summary", ty="byte_output")
    status = let("status", "i32", i(Result.OUTPUT_INVALID))
    released = let("release_status", "i32", i(0))
    rows = let("rows_read", "size", size(0))
    bank = let("confirmed_bank", "size", size(0))
    use = n("with_c_resource", resource=source, args=[r(context)], release_result=released, body=0,
            on_unavailable=block(set_(status, i(Result.SOURCE_UNAVAILABLE))))

    def invoke(imported, *args):
        return n("unsafe_c_call", **{"import":imported,"scope":use,"args":list(args)})

    remaining = b("size_subtract", r(expected), r(rows))
    response = let("advance_response", "size", invoke(advance, r(bank), remaining))
    tag = let("tag", "i32", narrow(b("size_shift_right", r(response), size(32))))
    result = let("batch_amount", "size", n("size_from_u32", value=narrow(r(response))))

    def kind(value):
        return b("equal", r(tag), i(value))

    def done(code):
        return set_(status, i(code))

    update_seen = set_(rows, b("size_add", r(rows), r(result)))
    toggle = set_(bank, b("size_subtract", size(1), r(bank)))
    within_remaining = b("and", b("size_less_than", r(result), size(MAX_BATCH + 1)),
                         b("or", b("size_less_than", r(result), b("size_subtract", r(expected), r(rows))),
                           b("size_equal", r(result), b("size_subtract", r(expected), r(rows)))))
    same_count = b("size_equal", r(rows), r(expected))
    known_rejections = {
        Batch.READ_FAILED: Result.READING_FAILED,
        Batch.OVERFLOW: Result.COUNT_OVERFLOW,
        Batch.ROWS_EXCEEDED: Result.ROWS_INCONSISTENT,
    }
    loop = n("while", condition=b("equal", r(status), i(1)), body=block(
        response, tag, result, done(Result.LAYOUT_FAILED),
        if_(kind(Batch.BATCH), [if_(within_remaining, [update_seen, toggle, done(1)],
                                  [done(Result.ROWS_INCONSISTENT)])]),
        if_(kind(Batch.END), [if_(same_count, [done(0)], [done(Result.ROWS_INCONSISTENT)])]),
        if_(kind(Batch.ZONE_INVALID), [
            set_(rows, b("size_add", r(rows), r(result))), done(Result.ZONE_FAILED)]),
        *(if_(kind(event), [done(code)]) for event, code in known_rejections.items()),
    ))
    e.requests[use]["node"]["body"] = block(if_(b("equal", invoke(schema), i(0)),
                                               [done(1),loop], [done(Result.SCHEMA_INVALID)]))
    check_close = if_(b("equal", r(status), i(0)),
                      [if_(b("equal", r(released), i(0)), [], [done(Result.CLOSE_FAILED)])])
    byte = n("parameter", name="byte", ty="size")
    shifted = b("size_shift_right", r(rows), b("size_multiply", r(byte), size(8)))
    written = n("view_write_byte", view=r(summary), index=r(byte), value=b("bit_and",narrow(shifted),i(255)))
    report_rows = n("for_range", index=byte, start=size(0), end=size(8),
                    body=block(n("discard", value=written)))
    report_bank = n("discard", value=n("view_write_byte", view=r(summary), index=size(8), value=narrow(r(bank))))
    fits = b("size_equal", n("view_len",view=r(summary)),size(SUMMARY_BYTES))
    name = "parquet_consume_stream"
    entry = n("function", name=name, params=[context, expected, summary], returns="i32",
              result=r(status), body=block(status, released, rows, bank, if_(fits,[use,check_close,report_rows,report_bank])))
    export = n("c_export", symbol=name, function=entry, signature=dict(
        params=["const_u8_bytes","size","mutable_u8_bytes"], returns="i32"))
    n("module", name="parquet_stream", functions=[entry], exports=[entry])
    for capacity, code in ((3,Result.OUTPUT_INVALID),(SUMMARY_BYTES,Result.SOURCE_UNAVAILABLE)):
        n("requirement", statement="Reject a missing input stream or incorrect reporting buffer.", targets=[export],
          retained=True, inputs=[[], {"size":0}, {"output":{"initial":[37]*capacity,
                                                     "expected":[37]*capacity if capacity==3 else [0]*capacity}}],
          expected_result=code)


def setup_bridge(work, include, generated):
    lines = ["#pragma once"]
    for group in (Batch,Result):
        lines.extend(f"#define MZ_{member.name} ({member.value})" for member in group)
    lines.append(f"#define MZ_SUMMARY_BYTES {SUMMARY_BYTES}")
    (work / "stream_layout.h").write_text("\n".join(lines)+"\n")
    obj = work / "bridge.o"
    archive = work / "bridge.a"
    options = ["-DMZ_GENERATED_LOAN"] if generated else []
    run(["clang","-std=c17","-O2","-Wall","-Wextra","-Werror","-fPIC","-I",work,"-isystem",include,
         *options,"-c",HERE/"bridge.c","-o",obj],check=True)
    command = ["ar","rcsD",archive,obj] if LINUX else ["libtool","-static","-D","-o",archive,obj]
    run(command,check=True)
    with archive.open("rb") as source:
        digest = file_digest(source,"sha256").hexdigest()
    archive.replace(work/f"{digest}.a")
    return digest


def publish(compiler, work, include, generated=False):
    publish_batches(compiler, work)
    adapter = None
    if generated:
        ranges = HERE.parent / "foreign_loan_binding" / "loan_ranges.h"
        (work / ranges.name).write_bytes(ranges.read_bytes())
        adapter = generate(compiler, work/"zones.spg.json", work/"zone_loan.h",
                           "parquet_count_zone_batch",
                           dict(values=4*MAX_BATCH, validity=(MAX_BATCH+14)//8,
                                previous_counts=COUNTER_BYTES,next_counts=COUNTER_BYTES))
    pin = setup_bridge(work,include,generated)
    graph = work / "stream.spg.json"
    e = batch_edits()
    extend(e,pin)
    e.commit(compiler,graph)
    if adapter is not None:
        embedded = binding(compiler,graph,"parquet_count_zone_batch")
        isolated = adapter["binding"].copy()
        del isolated["graph_sha256"]
        if any(embedded[key] != value for key,value in isolated.items()):
            raise ValueError("the linked stream graph has a different loan consumer")
        adapter["linked_binding"] = embedded
    with patch.dict(environ, {"MIZUME_NATIVE_ARCHIVES":str(work)}):
        for artifact, output in (("c_header","stream.h"),("c_import_header","stream_imports.h")):
            reply,body = call(compiler,graph,"build",dict(artifact=artifact,output=output))
            if reply["isError"]:
                raise ValueError(body)
        reply,body = call(compiler,graph,"deliver",dict(artifact="dylib",revision=1,edits=[],
                                                         output=library_name("parquet-stream")))
    if reply["isError"]:
        raise ValueError(body)
    options = ["-DMZ_GENERATED_LOAN"] if generated else []
    run(["clang","-std=c17","-Werror","-I",work,"-isystem",include,"-include",work/"stream_imports.h",
         *options,"-fsyntax-only",HERE/"bridge.c"],check=True)
    return dict(bridge_sha256=pin,delivery=body,generated_adapter=adapter)


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("compiler",type=Path)
    p.add_argument("work",type=Path)
    p.add_argument("include",type=Path)
    p.add_argument("--generated-loan",action="store_true")
    args = p.parse_args()
    print(json.dumps(publish(args.compiler.resolve(),args.work.resolve(),args.include.resolve(),
                             generated=args.generated_loan),indent=2))
