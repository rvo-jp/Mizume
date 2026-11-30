"""Calibrate a checksum provider by relinking one pinned PNG program outside the Kernel."""

from argparse import ArgumentParser
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
from shutil import which
from subprocess import check_output, run
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.files.components import publish_component
from benchmarks.files.png_chunks import COMPONENT, check, controls, digest, reference
from benchmarks.files.png_framing import trials
from benchmarks.support import ROOT

PROGRAM_REVISION = "bda2ea70"
PROVIDER = Path(__file__).with_suffix(".c")
FOLD = re.compile(
    r"^define internal i32 @(?P<symbol>mizume\.view\.fold\.\d+)"
    r"\(\{ ptr, i64 \} %view, i32 %initial\) \{\n.*?^\}", re.MULTILINE | re.DOTALL
)


def capture_link_inputs(root, compiler, clang):
    spy = root / "clang"
    capture = root / "capture"
    capture.mkdir()
    spy.write_text(f"""#!{sys.executable}
import json
import os
from pathlib import Path
from shutil import copyfile
import sys
args = sys.argv[1:]
capture = Path({str(capture)!r})
known = {{'program.ll', 'file_runtime.c'}}
if any(Path(value).name == 'program.ll' and Path(value).is_file() for value in args):
    for value in args:
        name = Path(value).name
        if name in known and Path(value).is_file():
            copyfile(value, capture / name)
    (capture / 'args.json').write_text(json.dumps(args))
os.execv({str(clang)!r}, [{str(clang)!r}, *args])
""")
    spy.chmod(0o700)
    directory = root / "source/png-chunks"
    directory.mkdir(parents=True)
    spec = directory / COMPONENT.name
    spec.write_bytes(check_output(
        ["git", "show", f"{PROGRAM_REVISION}:apps/png-chunks/{COMPONENT.name}"], cwd=ROOT))
    data = json.loads(spec.read_bytes())
    views = [node for node in data["nodes"].values() if node["kind"] == "fold_view"]
    if len(views) != 1:
        raise ValueError("expected one borrowed-view checksum in the pinned component")
    update = data["nodes"][str(views[0]["update"])]
    if data["nodes"][str(update["function"])]["name"] != "update_png_crc32":
        raise ValueError("the captured checksum is not the pinned CRC update")
    with patch.dict(os.environ, {"PATH": os.pathsep.join([str(root), os.environ["PATH"]])}):
        receipt = publish_component(compiler, root / "program.spg.json", spec)
    return capture, receipt, digest(spec)


def substitute_checksum(source):
    functions = list(FOLD.finditer(source))
    if len(functions) != 1:
        raise ValueError("expected one borrowed-view checksum definition")
    original = functions[0]
    replacement = """define internal i32 @%s({ ptr, i64 } %%view, i32 %%initial) {
entry:
  %%data = extractvalue { ptr, i64 } %%view, 0
  %%length = extractvalue { ptr, i64 } %%view, 1
  %%result = call i32 @mizume_probe_crc32(ptr %%data, i64 %%length, i32 %%initial)
  ret i32 %%result
}""" % original["symbol"]
    declaration = "\ndeclare i32 @mizume_probe_crc32(ptr, i64, i32)\n"
    rewritten = source[:original.start()] + replacement + source[original.end():]
    return rewritten + declaration, sha256(original.group().encode()).hexdigest()


def link_provider(root, capture, clang):
    source = (capture / "program.ll").read_text()
    updated, proof = substitute_checksum(source)
    ir = capture / "program.provider.ll"
    ir.write_text(updated)
    executable = root / "png-provider"
    args = json.loads((capture / "args.json").read_text())
    outputs = args.index("-o")
    args[outputs + 1] = str(executable)
    by_name = {"program.ll": ir, "file_runtime.c": capture / "file_runtime.c"}
    for position, value in enumerate(args):
        if Path(value).name in by_name:
            args[position] = str(by_name[Path(value).name])
    run([clang, *args, "-x", "c", PROVIDER, "-lz"], check=True)
    return executable, proof


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--rust", type=Path, required=True)
    parser.add_argument("--input", nargs=2, action="append", metavar=("FILE", "SHA256"), required=True)
    parser.add_argument("--rounds", type=int, default=9)
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("rounds must be positive")
    clang = which("clang")
    if clang is None:
        parser.error("clang is required for this calibration")
    with TemporaryDirectory(prefix="mizume-crc-provider-") as temporary:
        root = Path(temporary).resolve()
        verify = root / "verify-provider"
        run([clang, "-O2", "-DMIZUME_CHECK_PROVIDER", PROVIDER, "-o", verify, "-lz"], check=True)
        provider_checks = json.loads(check_output([verify]))
        compiler = args.binary.resolve(strict=True)
        capture, receipt, component_hash = capture_link_inputs(root, compiler, clang)
        candidate, checksum_ir_sha256 = link_provider(root, capture, clang)
        programs = {
            "mizume_pure": [root / COMPONENT.parent.name],
            "mizume_zlib_provider": [candidate],
            "rust_crc32fast": [args.rust.resolve(strict=True)],
            "rust_zlib": [args.rust.resolve(strict=True), "--zlib"],
        }
        case = root / "controlled.png"
        for content in controls().values():
            case.write_bytes(content)
            expected = reference(BytesIO(content))
            for program, *flags in programs.values():
                check(program, case, expected, arguments=flags)
                check(program, "-", expected, input=content, arguments=flags)
        observations = []
        for filename, approved in args.input:
            source = Path(filename).resolve(strict=True)
            if digest(source) != approved:
                parser.error(f"the input {source.name} does not match the approved SHA-256")
            with source.open("rb") as file:
                expected = reference(file)
            assert expected[0] == 0, expected
            for program, *flags in programs.values():
                check(program, source, expected, arguments=flags)
                with source.open("rb") as file:
                    check(program, "-", expected, stdin=file, arguments=flags)
            sample = dict(input=source.name, bytes=source.stat().st_size, sha256=approved, **expected[1])
            if not args.check_only:
                sample.update(trials(programs, source, expected[1], args.rounds))
            observations.append(sample)
        result = dict(
            pinned_revision=PROGRAM_REVISION, compiler_sha256=digest(compiler), component_sha256=component_hash,
            replaced_fold_sha256=checksum_ir_sha256, provider_checks=provider_checks, controls=list(controls()),
            pure_native_cases=len(receipt["verified_requirements"]),
            programs={name: digest(command[0]) for name, command in programs.items()},
            inputs=observations,
        )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
