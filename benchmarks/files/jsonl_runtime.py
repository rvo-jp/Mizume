"""Measure complete native JSON Lines runs on matching inputs and outputs."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import platform
from statistics import median
from tempfile import TemporaryDirectory

from benchmarks.native.native_process import measured

SIZE = 64 << 20
WORKLOADS = ("ascii_short", "mixed_short", "ascii_long")


def make_input(path, workload):
    records = 0
    size = 0
    sha = sha256()
    with path.open("wb") as output:
        while True:
            if workload == "ascii_long":
                text = "a" * (65_536 + (records % 71))
            elif workload == "mixed_short":
                text = "東京 東京🌍 восстановлено 2026 café"
            else:
                text = "status pending with recovered data"
            value = {"event": records, "flags": [True, False, None], "payload": text}
            row = json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode() + b"\n"
            if size + len(row) > SIZE:
                break
            output.write(row)
            sha.update(row)
            size += len(row)
            records += 1
    expected = ('{"records":%d,"error":null,"line":null}\n' % records).encode()
    return size, sha.hexdigest(), expected


def sample(program, source, directory, expected):
    stdout, stderr = directory / "stdout", directory / "stderr"
    with stdout.open("wb") as out, stderr.open("wb") as err:
        status, usage = measured([program, source], timeout=15, stdout=out, stderr=err)
    if (status, stdout.read_bytes(), stderr.read_bytes()) != (0, expected, b""):
        raise RuntimeError(f"{program} did not produce the expected report on {source.name}")
    return {
        "wall_ms": round(usage["wall_ns"] / 1_000_000, 3),
        "cpu_ms": round(1000 * (usage["user_seconds"] + usage["system_seconds"]), 3),
        "peak_rss_bytes": usage["max_rss_bytes"],
    }


def compare(directory, binaries, trials):
    labels = list(binaries)
    for workload in WORKLOADS:
        source = directory / workload
        size, fingerprint, expected = make_input(source, workload)
        samples = {name: [] for name in labels}
        for index in range(trials + 1):
            first = index % len(labels)
            for label in labels[first:] + labels[:first]:
                usage = sample(binaries[label], source, directory, expected)
                if index != 0:
                    samples[label].append(usage)
        source.unlink()
        yield workload, {
            "input_bytes": size,
            "input_sha256": fingerprint,
            "expected_stdout": expected.decode(),
            "samples": samples,
            "medians": {
                label: {key: median(row[key] for row in rows) for key in rows[0]}
                for label, rows in samples.items()
            },
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("result", type=Path)
    parser.add_argument("--variant", nargs=2, metavar=("LABEL", "EXECUTABLE"),
                        action="append", required=True)
    parser.add_argument("--trials", type=int, default=7)
    args = parser.parse_args()
    binaries = {label: Path(path).resolve(strict=True) for label, path in args.variant}
    if len(binaries) < 2 or len(binaries) != len(args.variant) or args.trials < 1:
        parser.error("specify at least two unique variants and one measured trial")
    with TemporaryDirectory() as temporary:
        cases = dict(compare(Path(temporary).resolve(), binaries, args.trials))
    report = {"host": platform.platform(), "cases": cases}
    args.result.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
