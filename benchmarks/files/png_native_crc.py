"""Compare checked PNG executables with and without the same static CRC as Rust."""

from argparse import ArgumentParser
from io import BytesIO
import json
import os
from pathlib import Path
import re
from statistics import median
from subprocess import check_output
import sys
from tempfile import TemporaryDirectory, TemporaryFile
from unittest.mock import patch

from benchmarks.files.components import publish_component
from benchmarks.files.png_chunks import COMPONENT, check, controls, digest, reference
from benchmarks.native.native_process import measured


APPROVAL = "MIZUME_APPROVED_CRC32_ARCHIVE"


def matching_archives(directory, pin):
    try:
        return digest(directory / f"{pin}.a") == digest(directory / "libz.a") == pin
    except OSError:
        return False


def trial(program, source, expected):
    with TemporaryFile() as output, TemporaryFile() as errors:
        status, usage = measured([*program, source], stdout=output, stderr=errors, timeout=45)
        output.seek(0)
        errors.seek(0)
        assert status == 0 and not errors.read() and json.load(output) == expected, program
        return (usage["user_seconds"] + usage["system_seconds"]) * 1000


def native_program(compiler, folder, pin):
    folder.mkdir()
    snapshot = folder / "png.spg.json"
    with patch.dict(os.environ):
        os.environ.pop(APPROVAL, None)
        if pin is not None:
            os.environ[APPROVAL] = pin
        receipt = publish_component(compiler, snapshot, COMPONENT)
    executable = folder / COMPONENT.parent.name
    assert digest(executable) == receipt["artifact"]["sha256"]
    return executable, receipt, digest(snapshot)


def linked_libraries(binary):
    if sys.platform == "darwin":
        output = check_output(["otool", "-L", binary], text=True)
        names = [line.strip().split(" (", 1)[0] for line in output.splitlines()[1:]]
    else:
        output = check_output(["readelf", "-d", binary], text=True)
        names = re.findall(r"\(NEEDED\).*?\[([^\]]+)\]", output)
    assert not any(re.match(r"libz(?:[.\-]|$)", Path(name).name) for name in names), names
    return names


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--rust", type=Path, required=True)
    parser.add_argument("--archives", type=Path, required=True)
    parser.add_argument("--pin", required=True)
    parser.add_argument("--input", nargs=2, action="append", required=True, metavar=("PNG", "SHA256"))
    parser.add_argument("--rounds", type=int, default=15)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("rounds must be positive")
    archives = args.archives.resolve(strict=True)
    if not matching_archives(archives, args.pin):
        parser.error("the pinned archive and libz.a must have the same supplied SHA-256")
    compiler = args.binary.resolve(strict=True)
    rust = args.rust.resolve(strict=True)
    with TemporaryDirectory(prefix="mizume-native-crc-") as scratch:
        folder = Path(scratch).resolve()
        with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(archives)}):
            pure, pure_receipt, pure_snapshot = native_program(compiler, folder / "pure", None)
            native, native_receipt, native_snapshot = native_program(compiler, folder / "native", args.pin)
        assert native_snapshot == pure_snapshot and "crc32" not in pure_receipt
        assert native_receipt["crc32"]["archive_sha256"] == args.pin
        libraries = dict(mizume_static_zlib=linked_libraries(native), rust_static_zlib=linked_libraries(rust))
        programs = {
            "mizume_pure": [pure],
            "mizume_static_zlib": [native],
            "rust_static_zlib": [rust, "--zlib"],
            "rust_crc32fast": [rust],
        }
        path = folder / "case.png"
        conformance = controls()
        for data in conformance.values():
            expected = reference(BytesIO(data))
            path.write_bytes(data)
            for program, *flags in programs.values():
                check(program, path, expected, arguments=flags)
                check(program, "-", expected, arguments=flags, input=data)
        rows = []
        for filename, expected_sha in args.input:
            source = Path(filename).resolve(strict=True)
            if digest(source) != expected_sha:
                parser.error(f"unexpected SHA-256 for {source.name}")
            with source.open("rb") as stream:
                expected = reference(stream)
            assert expected[0] == 0, expected
            for program, *flags in programs.values():
                with source.open("rb") as stream:
                    check(program, "-", expected, arguments=flags, stdin=stream)
            names = list(programs)
            elapsed = {name: [] for name in names}
            for round_number in range(args.rounds + 1):
                start = round_number % len(names)
                for name in names[start:] + names[:start]:
                    cpu_ms = trial(programs[name], source, expected[1])
                    if round_number:
                        elapsed[name].append(cpu_ms)
            rows.append(dict(input=source.name, sha256=expected_sha, bytes=source.stat().st_size,
                             result=expected[1], cpu_ms=elapsed,
                             cpu_medians_ms={name: median(times) for name, times in elapsed.items()}))
        print(json.dumps(dict(compiler_sha256=digest(compiler), rust_sha256=digest(rust),
                              pure_sha256=digest(pure), optimized_sha256=digest(native),
                              spg_sha256=native_snapshot, crc32=native_receipt["crc32"],
                              saved_cases=len(native_receipt["verified_requirements"]),
                              dynamic_dependencies=libraries, conformance_cases=len(conformance),
                              inputs=rows), indent=2))


if __name__ == "__main__":
    main()
