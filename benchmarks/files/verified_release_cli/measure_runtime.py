"""Measure three native executables against the same approved release inputs."""

from argparse import ArgumentParser
from hashlib import sha256
from itertools import cycle
import json
from os import posix_spawn, uname, wait4, WIFEXITED, WEXITSTATUS
from pathlib import Path
from statistics import median, quantiles
from tarfile import REGTYPE
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from benchmarks.files.public_release_content.verify import APPROVED_MANIFESTS
from benchmarks.files.verified_release_cli.compare_reference import Attachment, fixture
from benchmarks.files.verified_release_cli.diff import expected_report
from benchmarks.native.verified_gzip_range.verify import ASSET_SHA


def distribution(samples):
    deciles = quantiles(samples, n=10, method="inclusive")
    return {"median": median(samples), "p10": deciles[0], "p90": deciles[-1]}


def observe(binary, output, sides):
    options = [str(value) for side in sides for value in side.argv()]
    start = perf_counter_ns()
    pid = posix_spawn(binary, [str(binary), *options, str(output)], {"PATH": ""})
    _, status, usage = wait4(pid, 0)
    duration = (perf_counter_ns() - start) / 1e6
    assert WIFEXITED(status) and WEXITSTATUS(status) == 0, (binary, status)
    rss_scale = 1024 if uname().sysname == "Linux" else 1
    return duration, (usage.ru_utime + usage.ru_stime) * 1000, usage.ru_maxrss * rss_scale


def inputs(directory):
    for release, pin in APPROVED_MANIFESTS.items():
        sums = directory / release / "SHA256SUMS"
        name = f"mizume-{release[1:]}-source.tar.gz"
        archive = directory / release / name
        assert sha256(sums.read_bytes()).hexdigest() == pin
        assert sha256(archive.read_bytes()).hexdigest() == ASSET_SHA[name]
        yield Attachment(sums, name, archive, pin, ASSET_SHA[name])


def measure(arms, directory, repeats):
    with TemporaryDirectory(prefix="mizume-release-diff-runtime-") as temporary:
        root = Path(temporary).resolve()
        maximum = tuple(fixture(root / side, side, [
            ("p" * 150 + "/" + side[0] + "a" * 94 + f"{index:05}", 0o755, REGTYPE, b"")
            for index in range(8191, 0, -1)
        ]) for side in ("left", "rght"))
        workloads = {}
        for label, sides in (("public_releases", tuple(inputs(directory))), ("maximum_entries", maximum)):
            expected = expected_report(*sides).encode()
            samples = {name: [] for name in arms}
            order = list(arms)
            offsets = cycle(range(len(order)))
            for iteration in range(repeats + 3):
                offset = next(offsets)
                for name in order[offset:] + order[:offset]:
                    output = root / f"{name}.tsv"
                    observation = observe(arms[name], output, sides)
                    assert output.read_bytes() == expected
                    if iteration >= 3:
                        samples[name].append(observation)
            workloads[label] = dict(
                combined_input_bytes=sum(side.gzip.stat().st_size for side in sides),
                report_bytes=len(expected),
                arms={name: {metric: distribution(values)
                             for metric, values in zip(
                                 ("elapsed_ms", "cpu_ms", "max_rss_bytes"), zip(*trials), strict=True)}
                      for name, trials in samples.items()},
            )
        artifacts = {name: dict(bytes=binary.stat().st_size, sha256=sha256(binary.read_bytes()).hexdigest())
                     for name, binary in arms.items()}
    return dict(rounds=repeats, warmup_rounds=3, artifacts=artifacts, workloads=workloads)


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    resolved = lambda text: Path(text).resolve()
    p.add_argument("shared_module", type=resolved)
    p.add_argument("prior_derivation", type=resolved)
    p.add_argument("rust_library_baseline", type=resolved)
    p.add_argument("approved_releases", type=resolved)
    p.add_argument("--repeat", type=int, default=21)
    args = p.parse_args()
    if args.repeat < 2:
        p.error("the number of samples must be at least two")
    names = ("shared_module", "prior_derivation", "rust_library_baseline")
    print(json.dumps(measure({key: getattr(args, key) for key in names}, args.approved_releases, args.repeat), indent=2))
