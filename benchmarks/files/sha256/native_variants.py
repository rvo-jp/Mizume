"""Compare exact codegen with local bitwise and arm64 compression substitutions."""

from argparse import ArgumentParser
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
from random import Random
import re
from subprocess import run
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.files.components import publish_component
from benchmarks.files.sha256.compare import compare_processes
from benchmarks.files.sha256.verify import COMPONENT, digest

EXPECTED_IR = "82d065df5552a30c2230b5365b4f0c4a056f9beedbf066d8b729a985e1b1b0eb"
CAPTURE = """#!/bin/sh
set -eu
for argument do
    case "$argument" in
        */program.ll) cp "$argument" "$MIZUME_CAPTURE_DIR/program.ll";;
        */file_runtime.c) cp "$argument" "$MIZUME_CAPTURE_DIR/file_runtime.c";;
    esac
done
exec /usr/bin/clang "$@"
"""


def bitwise(raw):
    def replace(symbol, body, source):
        pattern = rf"(define internal [^\n]+ @mizume\.fn\.{symbol}\([^\n]+\) \{{\nentry:\n).*?\n\}}"
        changed, count = re.subn(pattern, lambda item: item[1] + body + "\n}", source, flags=re.S)
        assert count == 1
        return changed

    choose = """  %x = xor i32 %param_26, %param_27
  %y = and i32 %param_25, %x
  %ch = xor i32 %param_27, %y
  ret i32 %ch"""
    majority = """  %x = xor i32 %param_49, %param_50
  %y = and i32 %param_49, %param_50
  %z = and i32 %param_51, %x
  %maj = xor i32 %y, %z
  ret i32 %maj"""
    return replace(71, majority, replace(48, choose, raw))


def arm_compression(raw):
    start = raw.index("define internal %mizume.record.11 @mizume.fn.398(")
    end = raw.index("\n}", start) + 2
    fallback = raw[start:end].replace("@mizume.fn.398(", "@mizume.experiment.software.398(", 1)
    signature = "%mizume.record.11 %state, { ptr, i64 } %span, i32 %padding"
    replacement = f"""
declare void @mizume_experiment_sha256_block(ptr, ptr)
define internal %mizume.record.11 @mizume.fn.398({signature}) {{
entry:
  %capacity = extractvalue {{ ptr, i64 }} %span, 1
  %nomode = icmp eq i32 %padding, 0
  %enough = icmp uge i64 %capacity, 64
  %full = and i1 %nomode, %enough
  br i1 %full, label %fast, label %routine
fast:
  %buf = alloca %mizume.record.11, align 8
  store %mizume.record.11 %state, ptr %buf, align 8
  %base = extractvalue {{ ptr, i64 }} %span, 0
  call void @mizume_experiment_sha256_block(ptr %buf, ptr %base)
  %out = load %mizume.record.11, ptr %buf, align 8
  ret %mizume.record.11 %out
routine:
  %normal = call %mizume.record.11 @mizume.experiment.software.398({signature})
  ret %mizume.record.11 %normal
}}"""
    return raw[:start] + fallback + "\n" + replacement + raw[end:]


def capture(compiler, scratch):
    clang = scratch / "clang"
    clang.write_text(CAPTURE)
    clang.chmod(0o700)
    graph = scratch / "release.spg.json"
    with patch.dict(os.environ, {"MIZUME_CAPTURE_DIR": str(scratch),
                                 "PATH": str(scratch) + os.pathsep + os.environ["PATH"]}):
        receipt = publish_component(compiler, graph, COMPONENT)
    assert len(receipt["verified_requirements"]) == 15
    assert digest(scratch / "program.ll") == EXPECTED_IR, "requires the recorded pure codegen"
    tables = [node for node in json.loads(graph.read_bytes())["nodes"].values()
              if node["kind"] == "i32_table" and len(node["values"]) == 64]
    (rounds,) = tables
    constants = ", ".join(f"0x{value & 0xffffffff:08x}u" for value in rounds["values"])
    (scratch / "round_constants.h").write_text(
        f"static const uint32_t constants[64] = {{{constants}}};\n")


def build(scratch, name, ir, extra=(), flags=()):
    output = scratch / name
    run(["/usr/bin/clang", "-arch", "arm64", *flags, "-O2", "-Wno-override-module",
         "-x", "ir", ir, "-x", "c", "-DMIZUME_BYTE_LIMIT=8388608", "-DMIZUME_HANDLE_SIGPIPE",
         "-I", scratch, scratch / "file_runtime.c", *extra, "-o", output], check=True)
    return [output]


def verify_inputs(implementations):
    random = Random(256)
    lengths = [*range(258), 511, 512, 513, 4095, 4096, 4097, 32767, 32768, 32769, 130_011]
    for length in lengths:
        data = random.randbytes(length)
        expected = sha256(data).hexdigest().encode() + b"\n"
        for name, argv in implementations.items():
            result = run([*argv, "-"], input=data, capture_output=True, timeout=10)
            assert (result.returncode, result.stdout, result.stderr) == (0, expected, b""), (
                length, name, result)
    return len(lengths)


def measure(compiler, rust, sources, repeat):
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        raise ValueError("requires arm64 macOS")
    with TemporaryDirectory(prefix="mizume-sha-native-controls-") as directory:
        scratch = Path(directory).resolve()
        capture(compiler, scratch)
        original = scratch / "program.ll"
        bit_ir, arm_ir = scratch / "bitwise.ll", scratch / "hardware.ll"
        raw = original.read_text()
        bit_ir.write_text(bitwise(raw))
        arm_ir.write_text(arm_compression(raw))
        sources_arm = [Path(__file__).with_name("arm_probe.c")]
        implementations = {
            "control": build(scratch, "control", original),
            "bitwise": build(scratch, "bitwise", bit_ir),
            "hardware": build(scratch, "hardware", arm_ir, sources_arm),
            "hardware_lto": build(scratch, "hardware_lto", arm_ir, sources_arm, ("-flto=full",)),
            "rust_sha2": [rust],
        }
        return {
            "compiler_binary_sha256": digest(compiler), "program_ir_sha256": digest(original),
            "runtime_sha256": digest(scratch / "file_runtime.c"), "repeat": repeat,
            "synthetic_stdin_inputs": verify_inputs(implementations),
            "executables": {name: digest(argv[0]) for name, argv in implementations.items()},
            "workloads": compare_processes(scratch, implementations, sources, repeat),
        }


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("rust", type=Path)
    parser.add_argument("sources", type=Path, nargs="+")
    parser.add_argument("--repeat", type=int, default=7)
    args = parser.parse_args()
    if args.repeat <= 0:
        parser.error("repeat must be positive")
    print(json.dumps(measure(args.compiler.resolve(), args.rust.resolve(), args.sources,
                             args.repeat), indent=2))


if __name__ == "__main__":
    main()
