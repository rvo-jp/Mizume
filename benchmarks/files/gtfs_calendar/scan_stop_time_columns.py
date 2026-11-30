"""Calibrate shared CSV field scanning with two implementations and fixed inputs."""

from argparse import ArgumentParser
import csv
import json
from pathlib import Path
from statistics import median
from subprocess import check_output
from tempfile import TemporaryDirectory, TemporaryFile

from benchmarks.files.components import publish_component
from benchmarks.native.native_process import measured
from benchmarks.support import ROOT

from .mbta_import import digest
from .stop_time_diff import COMPONENT, compare_paths, extract


BASE = "c6b27facb685893b0d945712ee197dcece236693"


def compiler_applications(workspace, compiler):
    old_source = workspace / COMPONENT.parent.name
    old_source.mkdir()
    baseline = old_source / COMPONENT.name
    baseline.write_bytes(check_output(
        ["git", "show", f"{BASE}:{COMPONENT.relative_to(ROOT)}"], cwd=ROOT,
    ))
    apps = {}
    for name, component in (("baseline", baseline), ("shared_scan", COMPONENT)):
        local = workspace / name
        local.mkdir()
        result = publish_component(compiler, local / "projection.spg.json", component)
        executable = local / component.parent.name
        apps[name] = dict(executable=executable, sha256=result["artifact"]["sha256"],
                          checks=len(result["verified_requirements"]))
    return apps


def rewrite(path, output, *, reverse=False, quote=False):
    with path.open(encoding="utf-8-sig", newline="") as source, \
            output.open("x", encoding="utf-8", newline="") as target:
        rows = csv.reader(source, strict=True)
        writer = csv.writer(target, lineterminator="\n",
                            quoting=csv.QUOTE_ALL if quote else csv.QUOTE_MINIMAL)
        writer.writerows((list(reversed(row)) if reverse else row for row in rows))
    return output


def time_process(command, expected):
    with TemporaryFile() as stdout, TemporaryFile() as stderr:
        status, metrics = measured(command, stdout=stdout, stderr=stderr, timeout=120)
        stdout.seek(0)
        stderr.seek(0)
        error = stderr.read()
        if status != 0 or error or json.load(stdout) != expected:
            raise ValueError((command[0], status, error[:1000], expected))
    return {
        "wall_seconds": round(metrics["wall_ns"] / 1_000_000_000, 5),
        "cpu_seconds": round(metrics["user_seconds"] + metrics["system_seconds"], 5),
        "rss_bytes": metrics["max_rss_bytes"],
    }


def trial(commands, expected, repetitions):
    observations = []
    names = list(commands)
    for attempt in range(repetitions + 1):
        start = attempt % len(names)
        for name in names[start:] + names[:start]:
            metrics = time_process(commands[name], expected)
            if attempt:
                observations.append(dict(attempt=attempt, variant=name, **metrics))
    medians = {name: {field: median(o[field] for o in observations if o["variant"] == name)
                      for field in ("wall_seconds", "cpu_seconds", "rss_bytes")} for name in names}
    return dict(counts=expected, medians=medians, trials=observations)


def compare(workspace, compiler, archives, rust, repetitions):
    apps = compiler_applications(workspace, compiler)
    filenames = {}
    for name, (archive, sha256) in archives.items():
        target = workspace / (name + ".csv")
        extract(Path(archive), sha256, target)
        filenames[name] = target
    before, after, distant = (filenames[name] for name in ("before", "after", "distant"))
    adjacent_expected = compare_paths(before, after)
    distant_expected = compare_paths(before, distant)
    phases = dict(adjacent=(before, after), distant=(before, distant))
    for variant in ("reversed", "quoted"):
        phases[variant] = tuple(rewrite(path, workspace / f"{path.stem}-{variant}.csv",
                                       reverse=variant == "reversed", quote=variant == "quoted")
                                for path in (before, after))
    result = {}
    for phase, (left, right) in phases.items():
        commands = {name: [app["executable"], "--mode", "compare", left, right]
                    for name, app in apps.items()}
        if rust is not None:
            commands["rust"] = [rust, left, right]
        result[phase] = {
            "inputs": [dict(bytes=path.stat().st_size, sha256=digest(path)) for path in (left, right)],
            **trial(commands, distant_expected if phase == "distant" else adjacent_expected, repetitions),
        }
    return dict(baseline=BASE, repetitions=repetitions, phases=result,
                binaries={name: app["sha256"] for name, app in apps.items()},
                native_cases={name: app["checks"] for name, app in apps.items()},
                rust_sha256=digest(rust) if rust else None)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=lambda path: Path(path).resolve(strict=True))
    parser.add_argument("--rust", type=lambda path: Path(path).resolve(strict=True))
    parser.add_argument("--rounds", type=int, default=7)
    for label in ("before", "after", "distant"):
        parser.add_argument("--" + label, nargs=2, required=True, metavar=("ARCHIVE", "SHA256"))
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds must be positive")
    archives = {label: getattr(args, label) for label in ("before", "after", "distant")}
    with TemporaryDirectory(prefix="mizume-stop-time-column-scan-") as folder:
        evidence = compare(Path(folder), args.binary, archives, args.rust, args.rounds)
    print(json.dumps(evidence, indent=2))


if __name__ == "__main__":
    main()
