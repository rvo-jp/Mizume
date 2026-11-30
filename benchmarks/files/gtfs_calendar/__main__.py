"""Run the shipped CSV checks and the upstream DuckDB calendar import."""

import argparse
import csv
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import platform
from statistics import median
from subprocess import check_output, run
import sys
from tempfile import TemporaryDirectory

from benchmarks.files.components import publish_component
from benchmarks.native.native_process import measured
from benchmarks.support import ROOT

ADAPTER = Path(__file__).with_name("import.cjs")
COMPONENT = ROOT / "apps/gtfs-calendar-check/calendar.component.json"


def encode(records):
    stream = StringIO(newline="")
    csv.writer(stream).writerows(records)
    return stream.getvalue().encode()


def fixtures(data):
    rows = list(csv.reader(StringIO(data.decode("utf-8-sig"), newline=""), strict=True))
    header, row = rows[:2]
    if header != ["service_id", "date", "exception_type"]:
        raise ValueError(f"unrecognized reference header: {header!r}")
    yield "authentic", data, len(rows) - 1, None, True
    yield "reordered", encode((r[2], r[0], r[1]) for r in rows), len(rows) - 1, None, True
    yield "unknown_header", encode([[header[0], "day", header[2]], row]), None, ("invalid_columns", 1), False
    yield "duplicate_header", encode([[header[0], header[0], header[2]], row]), None, ("invalid_columns", 1), False
    yield "missing_header", encode([row]), None, ("invalid_columns", 1), False
    yield "bad_exception", encode([header, [row[0], row[1], "3"]]), None, ("invalid_exception_type", 2), False
    yield "bad_date", encode([header, [row[0], "20250230", row[2]]]), None, ("invalid_date", 2), False
    yield "empty_service_id", encode([header, ["", row[1], row[2]]]), None, ("invalid_service_id", 2), False
    yield "duplicate_key", encode([header, row, row]), 2, None, False
    yield "inconsistent_width", encode([header, row[:-1]]), None, ("inconsistent_column_count", 2), False
    yield "date_suffix", encode([header, [row[0], row[1] + "extra", row[2]]]), 1, ("invalid_date", 2), True
    yield "padded_exception", encode([header, [row[0], row[1], " " + row[2] + " "]]), 1, ("invalid_exception_type", 2), True


def observe(command, directory):
    with TemporaryDirectory(dir=directory) as temporary:
        stdout = Path(temporary) / "stdout"
        stderr = Path(temporary) / "stderr"
        rss = Path(temporary) / "rss"
        if sys.platform == "linux":
            # The fork from this Python process inherits its large pre-exec RSS.
            # Start the timed executable from GNU time's much smaller process.
            command = ["/usr/bin/time", "-f", "%M", "-o", rss, *command]
        with stdout.open("wb") as out, stderr.open("wb") as err:
            status, usage = measured(command, cwd=directory, stdout=out, stderr=err)
        if sys.platform == "linux":
            usage["max_rss_bytes"] = 1024 * int(rss.read_text().splitlines()[-1])
        return dict(status=status, stdout=stdout.read_text(), stderr=stderr.read_text()), usage


def verify(name, syntax, calendar, imported, rows, problem, expected_import):
    if syntax["status"] != (65 if name == "inconsistent_width" else 0):
        raise ValueError(f"{name}: unexpected generic CSV result {syntax!r}")
    if problem is None:
        status, stream, other = 0, "stdout", "stderr"
        expected_report = dict(records=rows, error=None)
    else:
        status, stream, other = 65, "stderr", "stdout"
        expected_report = dict(error=problem[0], record=problem[1])
    if (calendar["status"] != status or calendar[other]
            or not calendar[stream] or json.loads(calendar[stream]) != expected_report):
        raise ValueError(f"{name}: unexpected calendar result {calendar!r}")
    if imported["accepted"] != expected_import:
        raise ValueError(f"{name}: unexpected DuckDB result {imported!r}")
    if (expected_import and imported["count"] != rows
            or not expected_import and imported["tables_after_rollback"] != 0):
        raise ValueError(f"{name}: unexpected DuckDB row count or rollback {imported!r}")


def verify_rust_requirements(binary, directory):
    def contents(value):
        return value.encode() if isinstance(value, str) else bytes(value)

    nodes = json.loads(COMPONENT.read_bytes())["nodes"].values()
    count = 0
    for node in nodes:
        if node["kind"] != "requirement" or not node.get("retained") or "exit_code" not in node:
            continue
        with TemporaryDirectory(dir=directory) as temporary:
            work = Path(temporary)
            files = node.get("files", {})
            streams = node.get("streams", {})
            for name, raw in files.get("setup", {}).items():
                (work / name).write_bytes(contents(raw))
            result = run([binary, *node["argv"]], cwd=work,
                         input=contents(streams.get("stdin", "")), capture_output=True, timeout=12)
            expected = (node["exit_code"], contents(streams.get("stdout", "")),
                        contents(streams.get("stderr", "")))
            if (result.returncode, result.stdout, result.stderr) != expected:
                raise ValueError(f"Rust did not satisfy {node['statement']}: {result!r}")
            for name, raw in files.get("expect", {}).items():
                path = work / name
                if path.exists() != (raw is not None) or raw is not None and path.read_bytes() != contents(raw):
                    raise ValueError(f"Rust did not preserve {name} for {node['statement']}")
        count += 1
    return count


def compare(args, directory):
    (directory / "syntax").mkdir()
    (directory / "calendar").mkdir()
    publish_component(args.baseline, directory / "syntax/graph.spg.json",
                      ROOT / "apps/delimited-check/checker.component.json")
    delivery = publish_component(args.compiler, directory / "calendar/graph.spg.json", COMPONENT)
    report = {"inputs": {}, "timing": {}, "retained_requirements": len(delivery["verified_requirements"])}
    commands = {
        "syntax": [directory / "syntax/delimited-check", "--format", "csv", "input.csv"],
        "calendar": [directory / "calendar/gtfs-calendar-check", "input.csv"],
        "importer": [args.node, ADAPTER, args.importer],
    }
    if args.rust:
        report["rust_retained_requirements"] = verify_rust_requirements(args.rust, directory)
        commands["rust"] = [args.rust, "input.csv"]
    source = directory / "input.csv"
    for name, contents, rows, problem, accepted in fixtures(args.feed.read_bytes()):
        source.write_bytes(contents)
        outputs = {label: observe(command, directory)[0] for label, command in commands.items()}
        oracle = outputs.pop("importer")
        if oracle["status"] != 0 or oracle["stderr"]:
            raise ValueError(f"upstream adapter failed: {oracle!r}")
        imported = json.loads(oracle["stdout"])
        verify(name, outputs["syntax"], outputs["calendar"], imported, rows, problem, accepted)
        if args.rust and outputs["rust"] != outputs["calendar"]:
            raise ValueError(f"{name}: Rust and Mizume disagreed: {outputs['rust']!r}, {outputs['calendar']!r}")
        if name == "reordered" and imported != report["inputs"]["authentic"]["importer"]:
            raise ValueError("reordered columns changed the imported counts")
        report["inputs"][name] = dict(bytes=len(contents), sha256=sha256(contents).hexdigest(),
                                      **outputs, importer=imported)
        if name == "authentic":
            labels = list(commands)
            samples = {label: [] for label in labels}
            for index in range(args.trials):
                first = index % len(labels)
                for label in labels[first:] + labels[:first]:
                    observed, metrics = observe(commands[label], directory)
                    if observed != (oracle if label == "importer" else outputs[label]):
                        raise ValueError(f"{label} changed its answer in measured run {index}")
                    samples[label].append(metrics)
            report["timing"] = {
                label: dict(samples=measurements, medians={
                    key: median(sample[key] for sample in measurements) for key in measurements[0]
                })
                for label, measurements in samples.items()
            }
        if source.read_bytes() != contents:
            raise ValueError(f"{name}: an input was changed")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("baseline", "compiler", "importer", "node", "feed"):
        parser.add_argument("--" + option, type=lambda path: Path(path).resolve(strict=True),
                            required=True)
    parser.add_argument("--rust", type=lambda path: Path(path).resolve(strict=True),
                        help="verify the same cases with a Rust calendar CLI")
    parser.add_argument("--trials", type=int, default=7)
    args = parser.parse_args()
    if args.trials < 1:
        parser.error("--trials must be positive")
    provenance = dict(
        host=platform.platform(),
        clang=check_output(["clang", "--version"], text=True).splitlines()[0],
        rss_source="GNU time" if sys.platform == "linux" else "wait4",
        node=check_output([args.node, "--version"], text=True).strip(),
        importer=check_output(["git", "-C", args.importer, "rev-parse", "HEAD"], text=True).strip(),
        duckdb={package: check_output(
            [args.node, "-p", f"require('./node_modules/@duckdb/{package}/package.json').version"],
            cwd=args.importer, text=True,
        ).strip() for package in ("node-api", "node-bindings")},
        compilers={key: sha256(getattr(args, key).read_bytes()).hexdigest()
                   for key in ("baseline", "compiler")},
        component_sha256=sha256(COMPONENT.read_bytes()).hexdigest(),
    )
    if args.rust:
        provenance["rust_executable_sha256"] = sha256(args.rust.read_bytes()).hexdigest()
    with TemporaryDirectory(prefix="mizume-gtfs-calendar-") as temporary:
        report = compare(args, Path(temporary))
    print(json.dumps({**provenance, **report}, indent=2))


if __name__ == "__main__":
    main()
