"""Replay the selected public observations from released dos2unix executables."""

import argparse
from collections import Counter
from itertools import product
import json
import os
from pathlib import Path
import re
from subprocess import run
from tempfile import TemporaryDirectory

VERSIONS = ("7.5.1", "7.5.2", "7.5.3", "7.5.4", "7.5.5")
ALPHABET = (b"A", b"\r", b"\n", b"\0")
KEEP = b"existing output"
LINE_END = {b"\r\n": "dos", b"\n": "unix", b"\r": "mac"}
ENV = dict(os.environ, LC_ALL="C")


def measure(binary, arguments, directory):
    return run([binary, *arguments], cwd=directory, env=ENV,
               capture_output=True, timeout=5, check=False)


def reference(content):
    tokens = list(re.finditer(rb"\r\n|\r|\n", content))
    counts = Counter(LINE_END[match.group()] for match in tokens)
    final = LINE_END[tokens[-1].group()] if tokens and tokens[-1].end() == len(content) else "noeol"
    return tuple(counts[mode] for mode in ("dos", "unix", "mac")), final


def samples():
    for length in range(5):
        yield from (b"".join(item) for item in product(ALPHABET, repeat=length))
    yield b"a" * 1023 + b"\r\n"
    yield b"a\r\n" * 4095 + b"\r"
    yield b"a" * 8192 + b"\r\n\0"
    yield b"a\r\r\n"
    yield b"\n\r\x00\n"


def study(builds):
    output = {}
    with TemporaryDirectory(prefix="dos2unix-benchmark-") as temporary:
        directory = Path(temporary)
        source, target = directory / "input", directory / "output"
        for version in VERSIONS:
            binary = builds / version / "dos2unix" / "dos2unix"
            assert version in measure(binary, ["--version"], directory).stdout.decode()
            errors = []
            variants = {"default": [], "with_eol": ["-e"]}
            if version == "7.5.5":
                variants["strict"] = ["--error-binary"]
            measured = Counter()
            selected = {}
            for data in dict.fromkeys(samples()):
                source.write_bytes(data)
                counts, last = reference(data)
                options = "-idumt" + ("e" if version != "7.5.1" else "")
                observed = measure(binary, [options, "input"], directory)
                fields = observed.stdout.decode().split()
                expected = [*map(str, counts), "binary" if b"\0" in data else "text"]
                if version != "7.5.1":
                    expected.append(last)
                expected.append("input")
                if observed.returncode != 0 or fields != expected:
                    errors.append(dict(source=data[:32].hex(), length=len(data),
                                       expected=expected, actual=fields))
                measured["report_inputs"] += 1
                for mode, arguments in variants.items():
                    target.write_bytes(KEEP)
                    observed = measure(binary, [*arguments, "-n", "input", "output"], directory)
                    result = target.read_bytes()
                    assert source.read_bytes() == data
                    measured[(mode, "binary" if b"\0" in data else "text",
                              observed.returncode, result == KEEP)] += 1
                    if data in (b"", b"A", b"A\r", b"A\n", b"A\r\n", b"A\0",
                                b"A\r\r\n", b"\r\r", b"\0"):
                        selected.setdefault(data.hex(), {})[mode] = [
                            observed.returncode, result.hex()
                        ]
            output[version] = dict(
                report_inputs=measured.pop("report_inputs"), report_mismatches=errors,
                conversion_counts=[[*key, count] for key, count in sorted(measured.items())],
                examples=selected,
            )
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("builds", type=Path)
    args = parser.parse_args()
    print(json.dumps(study(args.builds.resolve()), indent=2))


if __name__ == "__main__":
    main()
