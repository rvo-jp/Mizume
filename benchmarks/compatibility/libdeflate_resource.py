"""Check scoped libdeflate bindings using one independent zlib acceptance executable."""

from argparse import ArgumentParser
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import shutil
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.compatibility.zlib_count_contract import command
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.native.native_format import LINUX, SHARED_COMPILER_OPTIONS, library_name
from benchmarks.recovery.literal_repair_replay import call


RELEASES = {
    "v1.19": "dd12ff2b36d603dbb7fa8838fe7e7176fcbd4f6f",
    "v1.20": "275aa5141db6eda3587214e0f1d3a134768f557d",
}
PROBE = r"""
#include <dlfcn.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <zlib.h>

typedef size_t (*compress_once)(int32_t, const void *, size_t, void *, size_t);

int main(int argc, char **argv) {
    if (argc != 2) return 10;
    void *image = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
    if (!image) return 11;
    compress_once compress = (compress_once) dlsym(image, "compress_once");
    if (!compress) return 12;
    const int levels[] = {INT_MIN, -1, 0, 1, 6, 12, 13, INT_MAX};
    const size_t lengths[] = {0, 1, 7, 64, 257, 1023, 4096};
    const size_t capacities[] = {0, 1, 8192};
    unsigned cases = 0;
    uint8_t input[4096], output[8200], decoded[4096];
    uint32_t state = 0xab0421c3;
    for (unsigned pattern = 0; pattern < 2; ++pattern) {
        for (size_t i = 0; i < sizeof(input); ++i) {
            state ^= state << 13;
            state ^= state >> 17;
            state ^= state << 5;
            input[i] = pattern ? (uint8_t) state : (uint8_t) ('a' + i % 3);
        }
        for (size_t l = 0; l < sizeof(levels)/sizeof(*levels); ++l) {
            for (size_t n = 0; n < sizeof(lengths)/sizeof(*lengths); ++n) {
                for (size_t c = 0; c < sizeof(capacities)/sizeof(*capacities); ++c) {
                    int level = levels[l];
                    size_t length = lengths[n], capacity = capacities[c];
                    memset(output, 0xa5, sizeof(output));
                    size_t written = compress(level, input, length, output, capacity);
                    int invalid = level < 0 || level > 12;
                    size_t guard = invalid ? 0 : capacity;
                    for (size_t i = guard; i < sizeof(output); ++i) {
                        if (output[i] != 0xa5) return 20;
                    }
                    if (invalid || capacity < 2) {
                        if (written != 0) return 21;
                    } else {
                        if (!written || written > capacity) return 22;
                        uLong input_size = written;
                        uLongf decoded_size = sizeof(decoded);
                        if (uncompress2(decoded, &decoded_size, output, &input_size) != Z_OK
                                || decoded_size != length || input_size != written
                                || memcmp(decoded, input, length)) return 23;
                        if (!pattern && level > 0 && length == sizeof(input) && written > length / 8)
                            return 24;
                    }
                    ++cases;
                }
            }
        }
    }
    printf("%u\n", cases);
    dlclose(image);
    return 0;
}
"""
CPP = """
#include <cstdint>
#include <memory>
#include "libdeflate.h"

extern "C" size_t compress_once(int32_t level, const void *input, size_t length,
                               void *output, size_t capacity) {
    std::unique_ptr<libdeflate_compressor, decltype(&libdeflate_free_compressor)> compressor(
        libdeflate_alloc_compressor(level), libdeflate_free_compressor);
    return compressor ? libdeflate_zlib_compress(compressor.get(), input, length, output, capacity) : 0;
}
"""
RUST = """
use std::{ffi::{c_int, c_void}, ptr::NonNull};

#[repr(C)]
struct Compressor { _opaque: [u8; 0] }

unsafe extern "C" {
    fn libdeflate_alloc_compressor(level: c_int) -> *mut Compressor;
    fn libdeflate_free_compressor(handle: *mut Compressor);
    fn libdeflate_zlib_compress(handle: *mut Compressor, input: *const c_void, length: usize,
                               output: *mut c_void, capacity: usize) -> usize;
}

struct Owned(NonNull<Compressor>);
impl Drop for Owned {
    fn drop(&mut self) { unsafe { libdeflate_free_compressor(self.0.as_ptr()); } }
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn compress_once(level: c_int, input: *const c_void, length: usize,
                                      output: *mut c_void, capacity: usize) -> usize {
    let Some(handle) = NonNull::new(unsafe { libdeflate_alloc_compressor(level) }).map(Owned) else {
        return 0;
    };
    unsafe { libdeflate_zlib_compress(handle.0.as_ptr(), input, length, output, capacity) }
}
"""


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def build(checkout, expected, root, assets):
    if command(["git", "rev-parse", "HEAD"], checkout).decode().strip() != expected:
        raise ValueError(f"{checkout} must be at {expected}")
    root.mkdir()
    source = root / "upstream"
    source.mkdir()
    snapshot = command(["git", "archive", expected], checkout)
    command(["tar", "-xf", "-"], source, stdin=snapshot)
    output = root / "build"
    command(["cmake", "-S", source, "-B", output, "-DCMAKE_BUILD_TYPE=Release",
             "-DCMAKE_C_COMPILER=clang", "-DCMAKE_POSITION_INDEPENDENT_CODE=ON",
             "-DLIBDEFLATE_BUILD_SHARED_LIB=OFF", "-DLIBDEFLATE_BUILD_GZIP=OFF"], root)
    command(["cmake", "--build", output, "--parallel", "2", "--target", "libdeflate_static"], root)
    built = output / "libdeflate.a"
    archive = assets / f"{digest(built)}.a"
    shutil.copyfile(built, archive)
    return source, archive


def program(binary, graph, archive):
    edit = GraphEdits()
    dependency = edit.node("native_archive", name="libdeflate", sha256=archive)
    resource = edit.node("c_resource", c_tag="libdeflate_compressor", acquire="libdeflate_alloc_compressor",
                         acquire_params=["i32"], release="libdeflate_free_compressor",
                         archive={"dependency": dependency})
    params = ["const_bytes", "mutable_bytes"]
    compress = edit.node("c_import", symbol="libdeflate_zlib_compress",
                         signature={"params": params, "returns": "size"},
                         borrow={"resource": resource, "argument": 0})
    level = edit.node("parameter", name="level", ty="i32")
    source = edit.node("parameter", name="input", ty="byte_view")
    destination = edit.node("parameter", name="output", ty="byte_output")
    result = edit.node("let", name="written", ty="size", value=edit.node("size", value=0))
    argument = edit.read(level)
    scope = edit.next_id
    edit.node("with_c_resource", resource=resource, args=[argument], body=scope+1, on_unavailable=scope+2)
    body = edit.node("block", statements=[])
    edit.node("block", statements=[])
    write = edit.node("unsafe_c_call", **{"import": compress, "scope": scope,
                                         "args": [edit.read(source), edit.read(destination)]})
    assign = edit.node("set", binding=result, value=write)
    edit.requests.append(dict(op="replace", id=body, node=dict(kind="block", statements=[assign])))
    function = edit.node("function", name="compress_once", params=[level, source, destination], returns="size",
                         result=edit.read(result), body=edit.node("block", statements=[result, scope]))
    boundary = edit.node("c_export", symbol="compress_once", function=function,
                         signature={"params": ["i32", *params], "returns": "size"})
    edit.node("module", name="compressed", functions=[function], exports=[function])
    edit.node("requirement", statement="Return zero when no space is available", targets=[boundary],
              inputs=[6, [42], {"output": {"initial": [], "expected": []}}],
              expected_result={"size": 0}, retained=True)
    edit.commit(binary, graph)
    return dependency, argument


def controls(root, source, archive, probe):
    cpp = root / "control.cc"
    cpp.write_text(CPP)
    cpp_lib = root / library_name("control-cpp")
    command(["clang++", "-std=c++20", "-O2", *SHARED_COMPILER_OPTIONS,
             "-I", source, cpp, archive, "-o", cpp_lib], root)
    rust = root / "control.rs"
    rust.write_text(RUST)
    rust_lib = root / library_name("control-rust")
    command(["rustc", "--edition=2024", "--crate-type=cdylib", "-O", rust,
             "-C", f"link-arg={archive}", "-o", rust_lib], root)
    return {arm: int(command([probe, artifact], root)) for arm, artifact in
            (("cpp", cpp_lib), ("rust", rust_lib))}


def observe(binary, graph, probe, revision, name, edits=()):
    reply, result = call(binary, graph, "deliver", dict(revision=revision, output=name, edits=edits))
    if reply["isError"]:
        raise ValueError(result)
    artifact = graph.parent / name
    if (result["artifact"]["status"] != "published" or result["native_probe"]["artifact_sha256"] != digest(artifact)):
        raise ValueError(result)
    return dict(independent_cases=int(command([probe, artifact], graph.parent)),
                artifact_sha256=digest(artifact), revision=result["revision"])


def experiment(binary, repositories, root):
    assets = root / "archives"
    assets.mkdir()
    project = root / "project"
    project.mkdir()
    source_path = root / "probe.c"
    source_path.write_text(PROBE)
    probe = root / "probe"
    command(["clang", "-std=c17", "-O2", "-Wall", "-Wextra", "-Werror", source_path,
             "-lz", *(["-ldl"] if LINUX else []), "-o", probe], root)
    policy = root / "policy.json"
    policy.write_text(json.dumps(dict(format=1, artifact="dylib", native_probe=dict(
        executable=str(probe), sha256=digest(probe)))))
    graph = project / "program.spg.json"
    observations = {}
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(assets), "MIZUME_RELEASE_POLICY": str(policy)}):
        for version, repository in zip(RELEASES, repositories, strict=True):
            cohort = root / version
            source, archive = build(repository, RELEASES[version], cohort, assets)
            if not observations:
                dependency, argument = program(binary, graph, archive.stem)
                reply, header = call(binary, graph, "build", dict(artifact="c_import_header", output="imports.h"))
                if reply["isError"]:
                    raise ValueError(header)
                edits = []
            else:
                edits = [dict(op="replace", id=dependency, node=dict(
                    kind="native_archive", name="libdeflate", sha256=archive.stem))]

            client = cohort / "headers.c"
            client.write_text('#include "libdeflate.h"\n#include "imports.h"\n')
            for compiler, language, standard in (("clang", "c", "c17"), ("clang++", "c++", "c++20")):
                command([compiler, "-x", language, f"-std={standard}", "-fsyntax-only", "-Werror",
                         "-I", source, "-I", project, client], cohort)
            artifact = library_name("compress-" + version)
            measured = observe(binary, graph, probe, 1, artifact, edits)
            observations[version] = dict(source_commit=RELEASES[version], archive_sha256=archive.stem,
                                         import_header_checked_in=["C17", "C++20"],
                                         mizume=measured, controls=controls(cohort, source, archive, probe))

        stable = graph.read_bytes()
        mutant_name = library_name("wrong-level")
        reply, refusal = call(binary, graph, "deliver", dict(revision=2, output=mutant_name,
                             edits=[dict(op="replace", id=argument, node=dict(kind="i32", value=0))]))
        if (not reply["isError"] or graph.read_bytes() != stable or (project / mutant_name).exists()):
            raise ValueError("the type-correct change should not be released", refusal)
        [diagnostic] = refusal["diagnostics"]
        if diagnostic["code"] != "release_probe_failed" or diagnostic["release_probe_execution"]["code"] not in (20, 21):
            raise ValueError(refusal)
    return dict(host=platform.platform(), releases=observations, wrong_level_rejected=diagnostic,
                update_edits=len(edits))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("v119", type=Path)
    parser.add_argument("v120", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-libdeflate-") as directory:
        result = experiment(args.binary.resolve(), (args.v119.resolve(), args.v120.resolve()),
                            Path(directory).resolve())
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
