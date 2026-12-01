"""Compare fixed 64-byte and 32 KiB windows at the actual two CLI entry points."""

from argparse import ArgumentParser
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
from random import Random
from statistics import median
from subprocess import check_call, run
from tempfile import TemporaryDirectory
from threading import Thread

from benchmarks.native.native_process import measured

BUILD = """
import sys
from pathlib import Path
from benchmarks.files.components import publish_component
from benchmarks.support import ROOT
compiler, directory, component = map(Path, sys.argv[1:])
directory.mkdir()
receipt = publish_component(compiler, directory/'program.spg.json', ROOT/component)
assert len(receipt["verified_requirements"]) > 0
"""
APPS = {"sha256-file": "apps/sha256-file/digest.component.json",
        "sha256-export": "apps/sha256-export/export.component.json"}


def hash_file(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def result_ok(name, target, expected, process):
    assert (process.returncode, process.stderr) == (0, b""), process
    if name == "sha256-file":
        assert process.stdout == expected.encode() + b"\n", process
    else:
        assert not process.stdout and hash_file(target) == expected, process


def boundaries(root, name, binaries):
    lengths = [0, 55, 56, 63, 64, 65, 32767, 32768, 32769, 32823, 32824, 131073]
    rand = Random(32768)
    target = root/"copy"
    input_file = root/"input"
    for size in lengths:
        payload = rand.randbytes(size)
        input_file.write_bytes(payload)
        expected = sha256(payload).hexdigest()
        for binary in binaries.values():
            extra = [target, expected] if name == "sha256-export" else []
            for source, blob in ((input_file, None), ("-", payload)):
                result = run([binary, source, *extra], input=blob, capture_output=True, timeout=15)
                result_ok(name, target, expected, result)
            if extra:
                target.write_bytes(b"prior")
                bad = run([binary, input_file, target, "0" * 64], capture_output=True, timeout=15)
                assert (bad.returncode, bad.stdout, bad.stderr, target.read_bytes()) == (
                    65, b"", b'{"error":"sha256_mismatch"}\n', b"prior")
    return len(lengths)


def pipe_call(path, command, stdout, errors):
    sender_error = []
    f_in, f_out = os.pipe()

    def feed():
        try:
            with os.fdopen(f_out, "wb", buffering=0) as sink, path.open("rb") as source:
                while part := source.read(1153):
                    while part:
                        part = part[sink.write(part):]
        except OSError as error:
            sender_error.append(error)

    sender = Thread(target=feed)
    sender.start()
    try:
        return measured(command, stdin=f_in, stdout=stdout, stderr=errors, timeout=30)
    finally:
        os.close(f_in)
        sender.join()
        assert not sender_error, sender_error


def variants(compiler, baseline, current, sources, repeats):
    with TemporaryDirectory(prefix="mizume-sha-window-") as temporary:
        root = Path(temporary).resolve()
        results = {}
        for name, component in APPS.items():
            binaries = {}
            for label, checkout in (("64_byte", baseline), ("32KiB", current)):
                destination = root / (name + "-" + label)
                check_call(["python3", "-c", BUILD, compiler, destination, component], cwd=checkout)
                binaries[label] = destination / name
            result = dict(boundary_input_counts=boundaries(root, name, binaries),
                          executable_sha256={label: hash_file(p) for label,p in binaries.items()},
                          workloads={})
            target = root/"copy"
            for source in sources:
                expected = hash_file(source)
                for medium in ("file", "pipe"):
                    samples = {label:[] for label in binaries}
                    for round_index in range(repeats + 1):
                        labels = list(binaries)
                        rotation = round_index % len(labels)
                        for label in labels[rotation:] + labels[:rotation]:
                            target.write_bytes(b"prior")
                            extra = [target, expected] if name == "sha256-export" else []
                            output, diagnostic = root/"out", root/"err"
                            with output.open("wb") as stdout, diagnostic.open("wb") as errors:
                                if medium == "file":
                                    status, usage = measured([binaries[label], source, *extra],
                                                             stdout=stdout, stderr=errors)
                                else:
                                    status, usage = pipe_call(source, [binaries[label], "-", *extra],
                                                              stdout, errors)
                            assert (status, diagnostic.read_bytes()) == (0,b"")
                            if extra:
                                assert hash_file(target) == expected and not output.read_bytes()
                            else:
                                assert output.read_bytes() == expected.encode() + b"\n"
                            if round_index:
                                samples[label].append(usage)
                    result["workloads"][f"{source.name}/{medium}"] = dict(
                        bytes=source.stat().st_size,
                        cpu_ms={label:1000*median(row["user_seconds"]+row["system_seconds"] for row in rows)
                                for label,rows in samples.items()}, runs=samples)
            results[name] = result
        return dict(repetitions=repeats, physical_window=32768, pipe_write_bytes=1153,
                    compiler_binary_sha256=hash_file(compiler), apps=results)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("current", type=Path)
    parser.add_argument("sources", type=Path, nargs="+")
    parser.add_argument("--repeat", type=int, default=7)
    args = parser.parse_args()
    paths = tuple(p.resolve() for p in (args.compiler,args.baseline,args.current))
    print(json.dumps(variants(*paths, [p.resolve() for p in args.sources], args.repeat), indent=2))


if __name__ == "__main__":
    main()
