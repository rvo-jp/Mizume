"""Measure accepted calendar row checks on a real feed and a larger repeated input."""

import argparse
import csv
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import platform
from statistics import median
from tempfile import TemporaryDirectory

from .__main__ import observe


def compare(args, directory):
    data = args.feed.read_bytes()
    header, _, body = data.partition(b"\n")
    count = sum(1 for _ in csv.reader(StringIO(data.decode("utf-8-sig")), strict=True)) - 1
    if count < 1 or not body.endswith(b"\n"):
        raise ValueError("expected a feed with LF-terminated data records")
    if len(header) + 1 + len(body) * args.repeat > 1 << 30:
        raise ValueError("repeated input exceeds the calendar CLI's input limit")
    labels = list(args.variants)
    source = directory / "calendar_dates.csv"
    for name, repetitions in (("authentic", 1), ("large_repeat", args.repeat)):
        contents = header + b"\n" + body * repetitions
        source.write_bytes(contents)
        expected = dict(status=0, stdout='{"records":%d,"error":null}\n' % (count * repetitions),
                        stderr="")
        samples = {label: [] for label in labels}
        for index in range(args.trials + 1):
            first = index % len(labels)
            for label in labels[first:] + labels[:first]:
                observed, usage = observe([args.variants[label], source], directory)
                if observed != expected:
                    raise ValueError(f"{label} disagreed on {name}: {observed!r}")
                if index:
                    samples[label].append(usage)
        yield name, dict(input_bytes=len(contents), input_sha256=sha256(contents).hexdigest(),
                         records=count * repetitions, samples=samples,
                         medians={label: {key: median(s[key] for s in values) for key in values[0]}
                                  for label, values in samples.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--feed", required=True, type=Path)
    parser.add_argument("--variant", nargs=2, action="append", required=True, metavar=("LABEL", "CLI"))
    parser.add_argument("--repeat", type=int, default=28)
    parser.add_argument("--trials", type=int, default=7)
    args = parser.parse_args()
    args.variants = {label: Path(program).resolve(strict=True) for label, program in args.variant}
    if len(args.variants) != len(args.variant) or len(args.variants) < 2:
        parser.error("supply at least two uniquely labeled CLIs")
    if args.repeat < 1 or args.trials < 1:
        parser.error("--trials and --repeat must be positive")
    with TemporaryDirectory(prefix="mizume-calendar-runtime-") as temporary:
        report = dict(compare(args, Path(temporary)))
    print(json.dumps(dict(
        host=platform.platform(),
        executables={label: sha256(path.read_bytes()).hexdigest() for label, path in args.variants.items()},
        observations=report,
    ), indent=2))


if __name__ == "__main__":
    main()
