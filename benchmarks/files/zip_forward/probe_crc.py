"""Capture the actual CRC helper used for a native application and check it."""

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
from benchmarks.files.test_zip_store import COMPONENT


def capture(compiler, directory):
    # The backend's completed IR is copied before invoking the same Clang binary.
    clang = directory / "clang"
    ir = directory / "emitted.ll"
    clang.write_text(
        """#!/bin/sh
set -eu
for source in "$@"; do
  case "$source" in
    *program.ll) cp "$source" "$MIZUME_CAPTURE_IR" ;;
  esac
done
exec /usr/bin/clang "$@"
"""
    )
    clang.chmod(0o700)
    with patch.dict(os.environ):
        os.environ.pop("MIZUME_APPROVED_CRC32_ARCHIVE", None)
        os.environ["MIZUME_CAPTURE_IR"] = str(ir)
        os.environ["PATH"] = str(directory) + ":" + os.environ.get("PATH", "/usr/bin:/bin")
        receipt = publish_component(compiler, directory / "archive.spg.json", COMPONENT)
    return ir.read_text(), receipt["crc32_builtin"]


def extract(module):
    symbol = r"@mizume\.view\.crc32(?:\.arm64)?"
    wrapper = re.search(r"^define internal i32 (" + symbol + r")\(", module, re.M).group(1)
    declarations = re.findall(r"^declare i32 @llvm\.aarch64\.crc32[bx].*$", module, re.M)
    tables = re.findall(r"^@mizume\.crc32\.tables = .*?$", module, re.M)
    functions = re.findall(r"^define internal i32 (?:"
                           + symbol + r"|@mizume\.crc32\.(?:byte|word))\(.*?\n}",
                           module, re.M | re.S)
    assert functions and (declarations or tables)
    body = "\n".join([*declarations, *tables, *functions]) + "\n"
    return body, body + """
define i32 @crc_fold_check(ptr %data, i64 %length, i32 %seed) {
  %with_data = insertvalue {ptr,i64} poison, ptr %data, 0
  %view = insertvalue {ptr,i64} %with_data, i64 %length, 1
  %answer = call i32 """ + wrapper + """({ptr,i64} %view, i32 %seed)
  ret i32 %answer
}
"""


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("architecture", choices=["arm64", "x86_64"])
    args = parser.parse_args()
    harness = Path(__file__).with_name("crc_basis.c").resolve()
    with TemporaryDirectory(prefix="mizume-crc-basis-") as directory:
        work = Path(directory).resolve()
        module, selected = capture(args.compiler, work)
        body, verification = extract(module)
        ir, validator = work / "verification.ll", work / "verify-crc"
        ir.write_text(verification)
        run(["/usr/bin/clang", "-arch", args.architecture, "-O2", "-Wno-override-module",
             "-x", "ir", ir, "-x", "c", harness, "-lz", "-o", validator],
            check=True, timeout=30)
        checks = int(run([validator], check=True, capture_output=True, timeout=10).stdout)
        assert checks == 498
        print(json.dumps(dict(crc=selected, helper_sha256=sha256(body.encode()).hexdigest(),
                              native_cases=checks, basis_vectors=97, page_edge_lengths=17), indent=2))


if __name__ == "__main__":
    main()
