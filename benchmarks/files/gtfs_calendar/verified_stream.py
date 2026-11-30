"""Compare byte-for-byte verified replay with a shell using a private snapshot."""

import argparse
from hashlib import file_digest, sha256
import json
from pathlib import Path
from statistics import median
from subprocess import DEVNULL
from tempfile import TemporaryDirectory

from benchmarks.native.native_process import measured

SETUP = """set -euo pipefail
snapshot=$(mktemp)
trap 'rm -f "$snapshot"' EXIT
"""
CHECK_AND_REPLAY = 'cat "$snapshot"\n'
SHELL = {
    "file": SETUP + 'cp "$2" "$snapshot"\n"$1" "$snapshot" > /dev/null\n' + CHECK_AND_REPLAY,
    "stdin": SETUP + 'tee "$snapshot" | "$1" - > /dev/null\n' + CHECK_AND_REPLAY,
}


def run_case(directory, fixture, source, args, expected):
    commands = {
        "shell": ["/bin/bash", "-c", SHELL[source], "bench", args.baseline, fixture],
        "stream_mode": [args.candidate, "--emit", "csv", fixture if source == "file" else "-"],
    }
    if args.rust:
        commands["rust"] = [args.rust, *commands["stream_mode"][1:]]
    samples = {name: [] for name in commands}
    labels = list(samples)
    stdout, stderr = directory / "out", directory / "err"
    for index in range(args.trials + 1):
        first = index % len(labels)
        for label in labels[first:] + labels[:first]:
            with fixture.open("rb") as data, stdout.open("wb") as out, stderr.open("wb") as err:
                status, usage = measured(commands[label], stdout=out, stderr=err, timeout=45,
                                         stdin=data if source == "stdin" else DEVNULL)
            with stdout.open("rb") as output:
                observed = file_digest(output, "sha256").hexdigest()
            if status != 0 or observed != expected or stderr.stat().st_size != 0:
                raise ValueError(f"{label} did not replay {fixture.name} from {source}")
            if index:
                samples[label].append(round(usage["wall_ns"] / 1_000_000, 3))
    return dict(input_bytes=fixture.stat().st_size, input_sha256=expected, trials_ms=samples,
                median_ms={label: median(values) for label, values in samples.items()})


def compare(args, directory):
    authentic = args.feed.read_bytes()
    header, _, rows = authentic.partition(b"\n")
    if not rows or not authentic.endswith(b"\n"):
        raise ValueError("expected a header and LF-terminated input records")
    for name, data in (("authentic", authentic), ("large_repeat", header + b"\n" + rows * 28)):
        fixture = directory / name
        fixture.write_bytes(data)
        expected = sha256(data).hexdigest()
        for source in SHELL:
            yield f"{name}_{source}", run_case(directory, fixture, source, args, expected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("feed", "baseline", "candidate"):
        parser.add_argument(name, type=lambda p: Path(p).resolve(strict=True))
    parser.add_argument("--trials", type=int, default=9)
    parser.add_argument("--rust", type=lambda p: Path(p).resolve(strict=True),
                        help="compare a Rust CLI with the same --emit interface")
    args = parser.parse_args()
    if args.trials < 1:
        parser.error("--trials must be positive")
    with TemporaryDirectory(prefix="mizume-verified-byte-bench-") as temporary:
        print(json.dumps(dict(compare(args, Path(temporary))), indent=2))


if __name__ == "__main__":
    main()
