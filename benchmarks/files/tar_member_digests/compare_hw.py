"""Isolate block and window hardware compression on the delivered tar workload."""

from argparse import ArgumentParser
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import platform
import re
from statistics import median
from subprocess import run
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.files.components import publish_component
from benchmarks.native.native_process import measured

from .construction import materialize
from .verify import native_expected

CAPTURE = """#!/bin/sh
set -eu
for path do
    case "$path" in
        */program.ll) cp "$path" "$MIZUME_SHA_CAPTURE_DIR/program.ll";;
        */file_runtime.c) cp "$path" "$MIZUME_SHA_CAPTURE_DIR/file_runtime.c";;
    esac
done
exec /usr/bin/clang "$@"
"""


def hash_file(file):
    with file.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def captured(compiler, workspace):
    forwarding = workspace / "clang"
    forwarding.write_text(CAPTURE)
    forwarding.chmod(0o700)
    graph = workspace/"program.spg.json"
    with patch.dict(os.environ, {
        "MIZUME_SHA_CAPTURE_DIR": str(workspace),
        "PATH": str(workspace) + os.pathsep + os.environ["PATH"],
    }):
        receipt = publish_component(compiler,graph,materialize(compiler, workspace / "component"))
    assert len(receipt["verified_requirements"]) == 14
    nodes = json.loads(graph.read_bytes())["nodes"]
    symbols = {node["name"]:(int(i), node) for i,node in nodes.items() if node["kind"]=="function"}
    tables = [n for n in nodes.values() if n["kind"]=="i32_table" and len(n["values"])==64]
    constants = ", ".join(f"0x{v & 0xffffffff:08x}u" for v in tables[0]["values"])
    assert len(tables)==1
    (workspace/"round_constants.h").write_text(
        f"static const uint32_t constants[64] = {{{constants}}};\n")
    original=(workspace/"program.ll").read_text()
    return original,symbols


def siblings(source, symbol, form):
    pattern=rf"(^define internal [^\n]+ @mizume\.fn\.{symbol}\([^\n]+\) \{{\n).*?\n\}}"
    match=re.search(pattern,source,re.M|re.S)
    assert match
    # A captured definition starts on the same line as its internal symbol.
    assert "\n" not in match[1].rstrip("\n")
    signature=match.group().replace(f"@mizume.fn.{symbol}(", f"@mizume.reference.{symbol}(",1)
    return source[:match.start()] + signature + "\n" + form + source[match.end():]


def hardware_block(source, symbol, state):
    code=f"""declare void @mizume_experiment_sha256_block(ptr, ptr)
define internal {state} @mizume.fn.{symbol}({state} %state, {{ ptr, i64 }} %span, i32 %padding) {{
entry:
  %length = extractvalue {{ ptr, i64 }} %span, 1
  %whole = icmp uge i64 %length, 64
  %raw = icmp eq i32 %padding, 0
  %available = and i1 %whole, %raw
  br i1 %available, label %use_cpu, label %use_reference
use_cpu:
  %storage = alloca {state}, align 8
  store {state} %state, ptr %storage
  %bytes = extractvalue {{ ptr, i64 }} %span, 0
  call void @mizume_experiment_sha256_block(ptr %storage, ptr %bytes)
  %hashed = load {state}, ptr %storage
  ret {state} %hashed
use_reference:
  %known = call {state} @mizume.reference.{symbol}({state} %state, {{ ptr, i64 }} %span, i32 %padding)
  ret {state} %known
}}"""
    return siblings(source,symbol,code)


def hardware_window(source, symbol, absorb, state):
    code=f"""declare void @mizume_experiment_sha256_many(ptr, ptr, i64)
define internal {state} @mizume.fn.{symbol}({state} %state, {{ ptr, i64 }} %span) {{
entry:
  %length = extractvalue {{ ptr, i64 }} %span, 1
  %count = extractvalue {state} %state, 8
  %phase = extractvalue {state} %state, 9
  %within_old = icmp ult i64 %count, 2305843009213693952
  %within_window = icmp ule i64 %length, 32768
  %complete = icmp uge i64 %length, 64
  %open = icmp eq i32 %phase, 0
  %next_count = add i64 %count, %length
  %within_next = icmp ult i64 %next_count, 2305843009213693952
  %a = and i1 %within_old, %within_next
  %b = and i1 %within_window, %complete
  %c = and i1 %a, %b
  %may_accelerate = and i1 %c, %open
  br i1 %may_accelerate, label %cpu, label %reference
cpu:
  %count_blocks = lshr i64 %length, 6
  %full_length = shl i64 %count_blocks, 6
  %full_count = add i64 %count, %full_length
  %address = extractvalue {{ ptr, i64 }} %span, 0
  %buffer = alloca {state}, align 8
  %prepared = insertvalue {state} %state, i64 %full_count, 8
  store {state} %prepared, ptr %buffer
  call void @mizume_experiment_sha256_many(ptr %buffer, ptr %address, i64 %count_blocks)
  %after = load {state}, ptr %buffer
  %leftover = sub i64 %length, %full_length
  %all = icmp eq i64 %leftover, 0
  br i1 %all, label %entire, label %tail
entire:
  ret {state} %after
tail:
  %trailing = getelementptr i8, ptr %address, i64 %full_length
  %part = insertvalue {{ ptr, i64 }} poison, ptr %trailing, 0
  %partial = insertvalue {{ ptr, i64 }} %part, i64 %leftover, 1
  %terminal = call {state} @mizume.fn.{absorb}({state} %after, {{ ptr, i64 }} %partial)
  ret {state} %terminal
reference:
  %other = call {state} @mizume.reference.{symbol}({state} %state, {{ ptr, i64 }} %span)
  ret {state} %other
}}"""
    return siblings(source,symbol,code)


def build(scratch,label,source,hardware):
    dst=scratch/label
    ir=scratch/f"{label}.ll"
    ir.write_text(source)
    args=["/usr/bin/clang","-arch","arm64","-x","ir","-O2","-Wno-override-module",ir,
        "-x","c","-DMIZUME_BYTE_LIMIT=8388608","-DMIZUME_HANDLE_SIGPIPE",
        "-I",scratch,scratch/"file_runtime.c"]
    if hardware:
        args.append(Path(__file__).with_name("arm_probe.c"))
    run([*args,"-o",dst],check=True)
    return dst


def run_artifact(engine, sample, dest, expected, out,err):
    dest.write_bytes(b"previous retained output")
    with out.open("wb") as stdout,err.open("wb") as stderr:
        exit_code, sample_data=measured([engine,sample,dest],stdout=stdout,stderr=stderr)
    assert (exit_code,out.read_bytes(),err.read_bytes(),dest.read_bytes())==(0,b"",b"",expected)
    return sample_data


def compare(compiler,rust,inputs,repeats):
    if (platform.system(),platform.machine())!=("Darwin","arm64"):
        raise ValueError("this control uses macOS ARM's SHA instructions")
    with TemporaryDirectory(prefix="mizume-tar-sha-arm-") as name:
        work=Path(name).resolve()
        source,symbols=captured(compiler,work)
        comp,_=symbols["sha256_compress"]
        absorb,block_typ=symbols["sha256_absorb_block"]
        span,span_typ=symbols["absorb_tar_span"]
        assert block_typ["returns"]==span_typ["returns"]
        state=f'%mizume.record.{block_typ["returns"]["record"]}'
        field_types = ", ".join(["i32"]*8+["i64","i32"])
        assert f"{state} = type {{{field_types}}}" in source
        per_block=hardware_block(source,comp,state)
        per_window=hardware_window(source,span,absorb,state)
        execs={
            "control":build(work,"control",source,False),
            "per_block":build(work,"per_block",per_block,True),
            "per_window":build(work,"per_window",per_window,True),
            "rust_tar_sha2":rust,
        }
        reports = {}
        names=list(execs)
        for sample in inputs:
            expected,_ = native_expected(sample)
            dest, stdout, stderr=work/"manifest.tsv",work/"out",work/"err"
            wall={label:[] for label in execs}
            for index in range(repeats+1):
                offset=index % len(names)
                for label in names[offset:]+names[:offset]:
                    results=run_artifact(execs[label],sample,dest,expected,stdout,stderr)
                    if index:
                        wall[label].append(results)
            reports[sample.name]=dict(
                size=sample.stat().st_size, sha256=hash_file(sample), manifest_sha256=sha256(expected).hexdigest(),
                cpu_ms={label:median(1000*(a["user_seconds"]+a["system_seconds"]) for a in records)
                        for label,records in wall.items()}, runs=wall)
        return dict(repeats=repeats, compiler_sha256=hash_file(compiler),
                    captured_ir_sha256=sha256(source.encode()).hexdigest(),
                    executables={label:hash_file(path) for label,path in execs.items()},
                    workloads=reports)


def main():
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("compiler",type=Path)
    parser.add_argument("rust",type=Path)
    parser.add_argument("inputs",nargs="+",type=Path)
    parser.add_argument("--repeats",type=int,default=7)
    args=parser.parse_args()
    print(json.dumps(compare(args.compiler,args.rust,args.inputs,args.repeats),indent=2))


if __name__=="__main__":
    main()
