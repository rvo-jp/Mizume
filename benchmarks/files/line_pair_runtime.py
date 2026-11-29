"""Compare native two-input CLIs with equivalent bounded Rust controls."""

import argparse
from hashlib import file_digest, sha256
import json
from pathlib import Path
import platform
from statistics import median
from subprocess import run
from tempfile import TemporaryDirectory

from benchmarks.files.file_cli import fixture_data, fixture_key
from benchmarks.native.native_process import measured
from benchmarks.support import ROOT

SIZE = 64 << 20
COMPONENTS = {
    "compare": ROOT / "apps/line-compare/compare.component.json",
    "mask": ROOT / "apps/line-mask/mask.component.json",
}


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def verify_saved(executable, component):
    requirements = json.loads(component.read_bytes())["nodes"].values()
    cases = [node for node in requirements if node["kind"] == "requirement" and "argv" in node]
    for case in cases:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            files = case.get("files", {})
            for name, content in files.get("setup", {}).items():
                (root / name).write_bytes(fixture_data(fixture_key(content)))
            streams = case["streams"]
            stdin = fixture_data(fixture_key(streams["stdin"])) if "stdin" in streams else None
            result = run([executable, *case["argv"]], input=stdin, cwd=root, capture_output=True, timeout=20)
            if (result.returncode, result.stdout, result.stderr) != (
                case["exit_code"], *(fixture_data(fixture_key(streams[name])) for name in ("stdout", "stderr")),
            ):
                raise RuntimeError(f"{executable} disagrees with {case['statement']}: {result}")
            for name, content in files.get("expect", {}).items():
                path = root / name
                if content is None and not path.exists():
                    continue
                if content is not None and path.read_bytes() == fixture_data(fixture_key(content)):
                    continue
                raise RuntimeError(f"{executable} changed {name} unexpectedly in {case['statement']}")
    return len(cases)


def fixtures(root, mode):
    source, other = root / "left", root / "right"
    per_length = {
        "short": (b"alice,owner,example\n", b"bob,reader,example\r\n", b"bob,member,example\r\n"),
        "long": (b"a" * 65_535 + b"\r\n", b"b" * 65_523 + b"0\n", b"b" * 65_523 + b"1\n"),
    }
    for name, (first, second, changed) in per_length.items():
        block = first + second
        repeats = SIZE // len(block)
        source.write_bytes(block * repeats)
        if mode == "compare":
            other.write_bytes((first + changed) * repeats)
            report = dict(matched=repeats, changed=repeats, left_only=0, right_only=0, first_difference=2)
            yield name, 1, report, None
        else:
            other.write_bytes(b"1\r\n0\n" * repeats)
            report = dict(kept=repeats, rows=repeats * 2)
            yield name, 0, report, sha256(first * repeats).hexdigest()
    if mode == "compare":
        row = b"alice,owner,example\n"
        repeats = SIZE // len(row)
        source.write_bytes(row * repeats)
        other.write_bytes(row * (repeats // 8))
        report = dict(matched=repeats // 8, changed=0, left_only=repeats - repeats // 8,
                      right_only=0, first_difference=repeats // 8 + 1)
        yield "short_tail", 1, report, None


def observe(root, mode, executable, expected_status, report, output_sha256):
    arguments = [executable, root / "left", root / "right"]
    destination = root / "output"
    if mode == "mask":
        arguments.append(destination)
    # A successful command must replace the previous output on every trial.
    destination.write_bytes(b"previous output")
    out, err = root / "stdout", root / "stderr"
    with out.open("wb") as stdout, err.open("wb") as stderr:
        status, usage = measured(arguments, stdout=stdout, stderr=stderr)
    expected_output = (json.dumps(report, separators=(",", ":")) + "\n").encode()
    if (status, out.read_bytes(), err.read_bytes()) != (expected_status, expected_output, b""):
        raise RuntimeError(f"{executable} reported different results")
    if output_sha256 is not None and digest(destination) != output_sha256:
        raise RuntimeError(f"{executable} did not preserve the selected output bytes")
    return dict(cpu_ms=round(1000 * (usage["user_seconds"] + usage["system_seconds"]), 3),
                wall_ms=round(usage["wall_ns"] / 1_000_000, 3), rss_bytes=usage["max_rss_bytes"])


def compare(mode, binaries):
    accepted = {label: verify_saved(executable, COMPONENTS[mode]) for label, executable in binaries.items()}
    records = {}
    labels = list(binaries)
    with TemporaryDirectory() as directory:
        root = Path(directory)
        for case, status, report, expected in fixtures(root, mode):
            samples = {label: [] for label in labels}
            for trial in range(8):
                order = trial % len(labels)
                for label in labels[order:] + labels[:order]:
                    result = observe(root, mode, binaries[label], status, report, expected)
                    if trial:
                        samples[label].append(result)
            medians = {label: {metric: median(row[metric] for row in trials) for metric in trials[0]}
                       for label, trials in samples.items()}
            records[case] = dict(inputs={name: dict(bytes=(root / name).stat().st_size,
                                                  sha256=digest(root / name)) for name in ("left", "right")},
                                 exit_code=status, stdout=report, output_sha256=expected,
                                 medians=medians, samples=samples)
            print(mode, case, medians, flush=True)
    return dict(saved_checks=accepted, cases=records)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=tuple(COMPONENTS))
    parser.add_argument("report", type=Path)
    parser.add_argument("mizume", type=Path)
    parser.add_argument("rust", type=Path)
    parser.add_argument("--variant", nargs=2, action="append", default=[], metavar=("LABEL", "EXECUTABLE"))
    args = parser.parse_args()
    executables = dict(mizume=args.mizume.resolve(strict=True), rust=args.rust.resolve(strict=True))
    for label, binary in args.variant:
        if label in executables:
            parser.error(f"duplicate variant label: {label}")
        executables[label] = Path(binary).resolve(strict=True)
    result = compare(args.mode, executables)
    args.report.write_text(json.dumps(dict(host=platform.platform(), mode=args.mode, **result), indent=2) + "\n")


if __name__ == "__main__":
    main()
