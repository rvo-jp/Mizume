"""Grade the native SHA route as captured from ordinary delivery."""

from argparse import ArgumentParser
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from subprocess import run
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.files.components import publish_component
from benchmarks.support import ROOT, call

COMPONENT = ROOT/"apps/sha256-file/digest.component.json"
CAPTURE = """#!/bin/sh
set -eu
for file do
    case "$file" in
        */program.ll) cp "$file" "$MIZUME_SHA_CAPTURE/program.ll";;
        */file_runtime.c) cp "$file" "$MIZUME_SHA_CAPTURE/file_runtime.c";;
    esac
done
exec /usr/bin/clang "$@"
"""


def accepted(compiler, graph, operation, payload):
    reply, result = call(compiler, graph, operation, payload)
    assert not reply["isError"], result
    return result


def wrap(module, function, record):
    state = f"%mizume.record.{record}"
    module, matches = re.subn(r"^define i32 @main\(", "define internal i32 @mizume.release.main(",
                              module, flags=re.M)
    assert matches == 1
    return module + f"""
define void @mizume_sha_probe(ptr %seed, ptr %bytes, i64 %length, i32 %mode,
                              i32 %use_hardware, ptr %destination) {{
entry:
  %state = load {state}, ptr %seed, align 8
  %base = insertvalue {{ptr, i64}} poison, ptr %bytes, 0
  %block = insertvalue {{ptr, i64}} %base, i64 %length, 1
  %selected = icmp ne i32 %use_hardware, 0
  br i1 %selected, label %machine, label %reference
machine:
  %result = call {state} @mizume.fn.{function}({state} %state, {{ptr, i64}} %block, i32 %mode)
  store {state} %result, ptr %destination, align 8
  ret void
reference:
  %portable = call {state} @mizume.sha256.portable.{function}({state} %state, {{ptr, i64}} %block, i32 %mode)
  store {state} %portable, ptr %destination, align 8
  ret void
}}
"""


def probe(compiler):
    with TemporaryDirectory(prefix="mizume-sha-functional-controls-") as folder:
        work = Path(folder).resolve()
        script = work/"clang"
        script.write_text(CAPTURE)
        script.chmod(0o700)
        graph = work/"program.spg.json"
        target = work/"program.ll"
        with patch.dict(os.environ, {"MIZUME_SHA_CAPTURE":str(work),
                                     "PATH":str(work)+os.pathsep+os.environ["PATH"]}):
            receipt = publish_component(compiler,graph,COMPONENT)
            assert len(receipt["verified_requirements"])==15
            original = target.read_text()
            assert "@llvm.aarch64.crypto.sha256h(" in original
            saved = json.loads(graph.read_bytes())
            (function, recipe), = ((int(i),n) for i,n in saved["nodes"].items()
                                   if n["kind"]=="function" and n["name"]=="sha256_compress")
            record = recipe["returns"]["record"]

            recipe["name"] = "renamed_compression"
            renamed = accepted(compiler,graph,"deliver",dict(revision=saved["revision"],
                output="renamed",edits=[dict(op="replace",id=function,node=recipe)]))
            assert "@llvm.aarch64.crypto.sha256h(" in target.read_text()
            assert len(renamed["verified_requirements"]) == 15

            (table, changed), = ((int(i),n) for i,n in saved["nodes"].items()
                                 if n["kind"]=="i32_table" and len(n["values"])==64)
            changed["values"][27] ^= 1
            accepted(compiler,graph,"apply",dict(revision=renamed["revision"],
                edits=[dict(op="replace",id=table,node=changed)]))
            accepted(compiler,graph,"build",dict(output="mutated"))
            assert "@llvm.aarch64.crypto.sha256h(" not in target.read_text()
        checks = work/"checks.ll"
        checks.write_text(wrap(original,function,record))
        probe_program = work/"probe"
        run(["/usr/bin/clang","-arch","arm64","-O2","-Wno-override-module",
             "-x","ir",checks,"-x","c","-DMIZUME_BYTE_LIMIT=8388608","-DMIZUME_HANDLE_SIGPIPE",
             work/"file_runtime.c",Path(__file__).with_name("probe.c"),"-o",probe_program],
            check=True,timeout=30)
        signed = run([probe_program],check=True,capture_output=True,timeout=15)
        count = int(signed.stdout)
        assert count == 4294
        return dict(native_comparisons=count, arbitrary_seed_cases=4096,
                    end_of_page_cases=198, original_release_ir_sha256=sha256(original.encode()).hexdigest(),
                    compiler_sha256=sha256(compiler.read_bytes()).hexdigest(),
                    selected_after_structured_rename=True, rejected_after_round_constant_change=True)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler",type=Path)
    args = parser.parse_args()
    print(json.dumps(probe(args.compiler.resolve()),indent=2))


if __name__=="__main__":
    main()

