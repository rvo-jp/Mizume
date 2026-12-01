"""Build a Mizume consumer that holds two independent Arrow results."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from os import environ
from pathlib import Path
from subprocess import run
from unittest.mock import patch

from benchmarks.native.native_format import LINUX, library_name
from benchmarks.support import GraphEdits, call

HERE = Path(__file__).resolve().parent


def adapter(workspace, include):
    workspace.mkdir(parents=True, exist_ok=True)
    obj = workspace / "adapter.o"
    archive = workspace / "adapter.a"
    run(["clang", "-std=c17", "-O2", "-Wall", "-Wextra", "-Werror", "-I", include, "-fPIC",
         "-c", HERE / "adapter.c", "-o", obj], check=True)
    command = ["ar", "rcsD", archive, obj] if LINUX else ["libtool", "-static", "-D", "-o", archive, obj]
    run(command, check=True)
    pin = sha256(archive.read_bytes()).hexdigest()
    archive.replace(workspace / f"{pin}.a")
    return pin


def construct(compiler, graph, pin, *, early_release=False):
    e = GraphEdits()
    n, r, i, b = e.node, e.read, e.integer, e.binary

    def size(value):
        return n("size", value=value)

    def block(*statements):
        return n("block", statements=list(statements))

    def branch(condition, yes, no=()):
        return n("if", condition=condition, then_block=block(*yes), else_block=block(*no))

    def let(name, ty, value):
        return n("let", name=name, ty=ty, value=value)

    def set_value(binding, value):
        return n("set", binding=binding, value=value)

    def param(name, ty):
        return n("parameter", name=name, ty=ty)

    def function(name, params, returns, result, *parts):
        return n("function", name=name, params=params, returns=returns, result=result, body=block(*parts))

    dep = n("native_archive", name="Arrow C Stream adapter", sha256=pin)
    archive = {"dependency": dep}
    holder = n("c_resource", c_tag="mz_arrow_holder", acquire="mz_hold_arrow_stream",
               acquire_params=["const_u8_bytes"], release="mz_drop_arrow_holder", archive=archive)
    independent = {"acquire_independent": True} if early_release else {}
    batch = n("c_resource", c_tag="mz_arrow_batch", acquire="mz_acquire_arrow_batch", acquire_borrow={"resource": holder},
              release="mz_release_arrow_batch", archive=archive, **independent)

    def foreign(name, resource, returns, *params):
        return n("c_import", symbol="mz_" + name, signature=dict(params=list(params), returns=returns),
                 borrow=dict(resource=resource, argument=0))

    schema = foreign("check_arrow_schema", holder, "i32")
    unavailable_status = foreign("arrow_next_status", holder, "i32")
    if not early_release:
        close = foreign("finish_arrow_stream", holder, "i32")
    rows = foreign("arrow_batch_rows", batch, "size")
    cell = foreign("arrow_batch_cell", batch, "size", "size")

    def invoke(imported, scope, *args):
        return n("unsafe_c_call", **{"import": imported, "scope": scope, "args": list(args)})

    destination = param("destination", "byte_output")
    base = param("byte_offset", "size")
    word = param("word", "i32")
    byte = param("byte", "size")
    bits = n("size_low_i32", value=b("size_multiply", r(byte), size(8)))
    byte_value = b("bit_and", b("logical_shift_right", r(word), bits), i(255))
    put = n("view_write_byte", view=r(destination), index=b("size_add", r(base), r(byte)), value=byte_value)
    write = n("for_range", index=byte, start=size(0), end=size(4),
              body=block(n("discard", value=put)))
    store_word = function("write_report_word", [destination, base, word], "i32", i(0), write)

    context = param("host_stream_context", "byte_view")
    output = param("report", "byte_output")
    status = let("status", "i32", i(64))
    counts = [let(f"rows_{name}", "size", size(0)) for name in ("first", "second")]
    hashes = [let(f"hash_{name}", "i32", i(-2128831035)) for name in ("first", "second")]
    acquisition = n("with_c_resource", resource=holder, args=[r(context)], body=0,
                    on_unavailable=block(set_value(status, i(66))))
    def unavailable():
        return block(set_value(status, invoke(unavailable_status, acquisition)))

    children = [n("with_c_resource", resource=batch, acquire_scope=acquisition, body=0,
                  on_unavailable=unavailable()) for _ in counts]

    def ok():
        return b("equal", r(status), i(0))

    def aggregate(owned, count, hash_value):
        index = param("index", "size")
        packed = let("cell", "size", invoke(cell, owned, r(index)))
        data = n("size_low_i32", value=r(packed))
        tag = n("size_low_i32", value=b("size_shift_right", r(packed), size(32)))
        tag_hash = b("multiply", b("bit_xor", r(hash_value), tag), i(16777619))
        new_hash = b("multiply", b("bit_xor", tag_hash, data), i(16777619))
        loop = n("for_range", index=index, start=size(0), end=r(count),
                 body=block(packed, set_value(hash_value, new_hash)))
        return set_value(count, invoke(rows, owned)), loop

    first, second = children
    reads = [part for owned, count, hash_value in zip(children, counts, hashes, strict=True)
             for part in aggregate(owned, count, hash_value)]
    if early_release:
        e.requests[second]["node"].update(body=block(*reads), release_acquire_source=True)
    else:
        e.requests[second]["node"]["body"] = block(
            set_value(status, invoke(close, acquisition)), branch(ok(), reads))
    e.requests[first]["node"]["body"] = block(second)
    e.requests[acquisition]["node"]["body"] = block(
        set_value(status, invoke(schema, acquisition)), branch(ok(), [first]))

    def store(index, value):
        return n("discard", value=n("call", function=store_word, args=[r(output), size(index * 4), value]))

    output_words = [store(index, value) for index, value in enumerate((
        n("size_low_i32", value=r(counts[0])), r(hashes[0]),
        n("size_low_i32", value=r(counts[1])), r(hashes[1]),
    ))]
    enough = b("size_less_than", size(15), n("view_len", view=r(output)))
    produce = branch(enough, [acquisition, branch(ok(), output_words)])
    entry = function("analyze_arrow_pair", [context, output], "i32", r(status), status, *counts, *hashes, produce)
    exported = n("c_export", symbol="analyze_arrow_pair", function=entry,
                 signature=dict(params=["const_u8_bytes", "mutable_u8_bytes"], returns="i32"))
    n("requirement", statement="A short buffer must stay unchanged before requesting the stream.",
      targets=[exported], retained=True, expected_result=64,
      inputs=[[],{"output":{"initial":[9,7],"expected":[9,7]}}])
    n("module", name="arrow_stream", functions=[store_word, entry], exports=[entry])
    e.commit(compiler, graph)
    return dict(source_scope=acquisition, first_scope=first, second_scope=second, export=exported)


def publish(compiler, work, include, *, target_library=None, early_release=False):
    work.mkdir(parents=True, exist_ok=True)
    archives = work / "archives"
    pin = adapter(archives, include)
    graph = work / "arrow.spg.json"
    actors = construct(compiler, graph, pin, early_release=early_release)
    library = target_library or library_name("arrow-consumer")
    with patch.dict(environ, {"MIZUME_NATIVE_ARCHIVES": str(archives)}):
        for artifact in ("c_header", "c_import_header"):
            header = f"{artifact}.h"
            response, result = call(compiler, graph, "build", dict(artifact=artifact, output=header))
            if response["isError"]:
                raise ValueError(result)
        run(["clang", "-std=c17", "-Werror", "-I", include, "-include", work / "c_import_header.h",
             "-fsyntax-only", HERE / "adapter.c"], check=True)
        reply, summary = call(compiler, graph, "deliver", dict(
            revision=1, edits=[], artifact="dylib", output=library))
    if reply["isError"]:
        raise ValueError(summary)
    return dict(actors=actors, archive=pin, result=summary)


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    resolved = lambda arg: Path(arg).resolve()
    p.add_argument("compiler", type=resolved)
    p.add_argument("work", type=resolved)
    p.add_argument("arrow_include", type=resolved)
    p.add_argument("--early-release", action="store_true")
    args = p.parse_args()
    print(json.dumps(publish(args.compiler, args.work, args.arrow_include, early_release=args.early_release), indent=2))
