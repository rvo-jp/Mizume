"""Compare adjacent de-duplication with the same limits and byte observations."""
from argparse import ArgumentParser
from hashlib import file_digest, sha256
import json
from pathlib import Path
import platform
from statistics import median
from tempfile import TemporaryDirectory

from benchmarks.files.file_cli import check_component_observations
from benchmarks.native.native_process import measured
from benchmarks.support import ROOT

COMPONENT = ROOT / "apps/line-uniq/uniq.component.json"
LONG = b"a\x00" * 30_000
PADDING = b" \t" * 18_000
WORKLOADS = {
    "short_exact": (
        "exact", b"alpha unknown\n" * 3 + b"beta active\n" * 4, b"alpha unknown\nbeta active\n",
    ),
    "short_trimmed": (
        "trimmed", b"  alpha  \nalpha\n\talpha\t\n beta\n\tbeta\n", b"  alpha  \n beta\n",
    ),
    "long_trimmed": (
        "trimmed", b" " + LONG + b"\n\t" + LONG + b" \n" + LONG + b"b\n",
        b" " + LONG + b"\n" + LONG + b"b\n",
    ),
    "long_padding": (
        "trimmed", PADDING + b"a\n" + PADDING + b"a \n" + PADDING + b"b\n",
        PADDING + b"a\n" + PADDING + b"b\n",
    ),
}


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def compare(binaries):
    checks = {label: check_component_observations(binary, COMPONENT) for label, binary in binaries.items()}
    data = {}
    with TemporaryDirectory(prefix="mizume-unique-rows-") as temporary:
        directory = Path(temporary)
        source, output = directory / "input", directory / "output"
        labels = list(binaries)
        for name, (mode, input_unit, output_unit) in WORKLOADS.items():
            repeats = (64 << 20) // len(input_unit)
            source.write_bytes(input_unit * repeats)
            expected = sha256(output_unit * repeats).hexdigest()
            samples = {label: [] for label in labels}
            for trial in range(8):
                ordered = labels[trial % len(labels):] + labels[:trial % len(labels)]
                for label in ordered:
                    output.write_bytes(b"previous contents")
                    with (directory / "stdout").open("wb") as stdout, (directory / "stderr").open("wb") as stderr:
                        status, usage = measured([binaries[label], "--key", mode, source, output],
                                                 stdout=stdout, stderr=stderr)
                    if (status != 0 or (directory / "stdout").stat().st_size or
                        (directory / "stderr").stat().st_size or digest(output) != expected):
                        raise ValueError(f"{label} disagrees with the expected output of {name}")
                    if trial:
                        samples[label].append(dict(
                            cpu_ms=1000 * (usage["user_seconds"] + usage["system_seconds"]),
                            wall_ms=usage["wall_ns"] / 1_000_000,
                            rss_bytes=usage["max_rss_bytes"],
                        ))
            medians = {label: {field: median(row[field] for row in rows) for field in rows[0]}
                       for label, rows in samples.items()}
            print(name, medians, flush=True)
            data[name] = dict(input_bytes=source.stat().st_size, output_bytes=output.stat().st_size,
                              input_sha256=digest(source), output_sha256=expected,
                              samples=samples, medians=medians)
    return dict(host=platform.platform(), retained_examples=checks, cases=data)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("mizume", type=Path)
    parser.add_argument("rust", type=Path)
    parser.add_argument("--variant", action="append", nargs=2, default=[], metavar=("LABEL", "EXECUTABLE"))
    args = parser.parse_args()
    binaries = dict(mizume=args.mizume.resolve(), rust=args.rust.resolve())
    for label, executable in args.variant:
        if label in binaries:
            parser.error(f"duplicate executable label: {label}")
        binaries[label] = Path(executable).resolve()
    args.report.write_text(json.dumps(compare(binaries), indent=2) + "\n")


if __name__ == "__main__":
    main()
