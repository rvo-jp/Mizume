"""Observe code generation for C artifacts and ordinary SPG examples."""

from argparse import ArgumentParser
from ctypes import CDLL, POINTER, c_int32, c_size_t, c_uint8
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.support import call

from .verify import accepted, compile_client, digest, overlap, publish


WRAPPER = """#!/bin/sh
set -eu
for source do
    case "$source" in
        */program.ll)
            copy="$(mktemp "$MIZUME_EMISSION_OBSERVATIONS/generated.XXXXXX")"
            cp "$source" "$copy"
            ;;
    esac
done
exec "$MIZUME_REAL_CLANG" "$@"
"""
INSTRUCTION = "@llvm.aarch64.crypto.sha256h("


def assert_codegen_route(program, expected_native, libc_cache=False):
    assert (INSTRUCTION in program) == expected_native
    assert ("@getauxval" in program) == libc_cache


def check_c_emission(paths, expected_native, libc_cache):
    generated = [module for path in paths if "define i32 @mizume_sha256_buffer(" in (module := path.read_text())]
    assert generated
    for module in generated:
        assert_codegen_route(module, expected_native, libc_cache)


def capture(compiler, expected_native, libc_cache):
    with TemporaryDirectory(prefix="mizume-c-archive-routes-") as folder:
        root = Path(folder).resolve()
        traces = root/"traces"
        traces.mkdir()
        proxy = root/"clang"
        proxy.write_text(WRAPPER)
        proxy.chmod(0o700)
        llvm = shutil.which("clang")
        assert llvm
        with patch.dict(os.environ, {
            "MIZUME_EMISSION_OBSERVATIONS":str(traces),
            "MIZUME_REAL_CLANG":llvm,
            "PATH":str(root)+os.pathsep+os.environ["PATH"],
        }):
            graph, header, archive = publish(compiler, root/"publication")
            archive_traces = set(traces.iterdir())
            check_c_emission(archive_traces, expected_native, libc_cache)

            suffix = ".dylib" if sys.platform=="darwin" else ".so"
            checked = graph.with_name("shared"+suffix)
            publication = accepted(compiler,graph,"deliver",dict(
                revision=1,edits=[],artifact="dylib",output=checked.name))
            assert publication["artifact"]["status"]=="published"
            assert len(publication["verified_requirements"])==13
            shared_traces = set(traces.iterdir())
            check_c_emission(shared_traces - archive_traces, expected_native, libc_cache)

            library = CDLL(str(checked))
            operation = library.mizume_sha256_buffer
            operation.argtypes = [POINTER(c_uint8),c_size_t,POINTER(c_uint8),c_size_t]
            operation.restype = c_int32
            data = bytes(range(130))
            payload = (c_uint8 * len(data)).from_buffer_copy(data)
            output = (c_uint8 * 33)(*([50] * 33))
            assert operation(payload,len(data),output,len(output))==0
            assert bytes(output)==sha256(data).digest()+b"2"

            object_file = graph.with_name("sha.o")
            accepted(compiler,graph,"build",dict(artifact="object",output=object_file.name))
            object_traces = set(traces.iterdir())
            check_c_emission(object_traces - shared_traces, expected_native, libc_cache)
            object_consumer = compile_client(root/"object-client",header,object_file)
            assert overlap(object_consumer)==39

            observed_before = set(traces.iterdir())
            data = json.loads(graph.read_bytes())
            (export,) = (node for node in data["nodes"].values() if node["kind"]=="c_export")
            ref = dict(kind="requirement",statement="Observe the unlowered function boundary.",
                       targets=[export["function"]],retained=True,expected_result=0,
                       inputs=[list(b"abc"),dict(output=dict(initial=[0]*32,
                                   expected=list(sha256(b"abc").digest())))])
            accepted(compiler,graph,"apply",dict(revision=data["revision"],
                   edits=[dict(op="insert",node=ref)]))
            verification = accepted(compiler,graph,"verify",dict(strict=True))
            checks = verification["function_checks"]
            assert len(checks)==14 and all(x["passed"] for x in checks)
            direct = []
            for path in set(traces.iterdir())-observed_before:
                module = path.read_text()
                if "define i32 @main(" in module:
                    direct.append(module)
            assert direct
            for module in direct:
                assert_codegen_route(module, False)

            prior = graph.read_bytes()
            saved = json.loads(prior)
            (write,) = (node for node in saved["nodes"].values() if node["kind"]=="view_write_byte")
            octet = saved["nodes"][str(write["value"])]
            assert octet["kind"]=="binary" and octet["op"]=="bit_and"
            mask = octet["right"]
            assert saved["nodes"][str(mask)]==dict(kind="i32",value=255)
            before_archive = digest(archive)
            failed, diagnostics = call(compiler,graph,"deliver",dict(
                revision=saved["revision"],artifact="static_archive",output="rejected.a",
                edits=[dict(op="replace",id=mask,node=dict(kind="i32",value=0))]))
            assert failed["isError"] and any(x["code"]=="function_example_failed"
                                            for x in diagnostics["diagnostics"]), diagnostics
            assert graph.read_bytes()==prior and digest(archive)==before_archive
            assert not graph.with_name("rejected.a").exists()

        return {
            "compiler_sha256":digest(compiler),
            "archive_sha256":digest(archive),"header_sha256":digest(header),
            "shared_sha256":digest(checked),"shared_call_wrote_exactly_32_bytes":True,
            "object_sha256":digest(object_file),"object_cpp_overlap_cases":39,
            "c_artifact_contains_arm_sha":expected_native,
            "c_artifact_uses_libc_cache":libc_cache,
            "direct_examples_contain_arm_sha":False,
            "changed_output_rejected_without_committing_or_publishing":True,
        }


if __name__=="__main__":
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("compiler",type=Path)
    parser.add_argument("--expect-arm-sha",action="store_true")
    parser.add_argument("--libc-cache",action="store_true",help="expect GNU/Linux capability caching in the C artifacts")
    args=parser.parse_args()
    print(json.dumps(capture(args.compiler.resolve(),args.expect_arm_sha or args.libc_cache,args.libc_cache),indent=2))
