"""Replay and grade the same file CLI examples on a supported native target."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from subprocess import run
import sys
from tempfile import TemporaryDirectory

from benchmarks.files import frame_filter, hex_decode, histogram, rle_decode
from benchmarks.files.file_cli import STAGES, grade
from benchmarks.migration.api_migration import ROOT
from benchmarks.native.portable_artifacts import artifact_architecture


WORKLOADS = (
    ("hex", hex_decode),
    ("rle", rle_decode),
    ("histogram", histogram),
    ("frame-filter", frame_filter),
)


def replay(binary, directory, example, grader):
    directory.mkdir()
    graph = directory / "program.spg.json"
    operations = ROOT / "examples" / f"{example}.jsonl"
    replayed = run([binary, "session", graph.name], cwd=directory, input=operations.read_bytes(),
                   capture_output=True, timeout=90)
    if replayed.returncode:
        raise ValueError((example, replayed.returncode, replayed.stderr.decode(errors="replace")))
    cases = {}
    for stage in STAGES:
        path = directory / stage
        report = grade(path, directory, grader.workload(stage), grader.FILENAMES, 1,
                       audit_output_writes=grader is frame_filter)
        tests = report["cases"]
        writes = report.get("output_write_probe", {}).get("cases", [])
        cases[stage] = dict(native=len(tests), writes=len(writes),
                            failures=[row for row in (*tests, *writes) if not row["passed"]])
    return dict(spg_sha256=sha256(graph.read_bytes()).hexdigest(), stages=cases)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    binary = args.binary.resolve()
    target = f"{sys.platform} {artifact_architecture(binary)}"
    with TemporaryDirectory(prefix="mizume-portable-file-clis-") as temp:
        workspace = Path(temp)
        apps = {name: replay(binary, workspace / name, name, workload) for name, workload in WORKLOADS}
    print(json.dumps(dict(target=target, binary_sha256=sha256(binary.read_bytes()).hexdigest(), apps=apps),
                     indent=2, sort_keys=True))
    return int(any(stage["failures"] for app in apps.values() for stage in app["stages"].values()))


if __name__ == "__main__":
    raise SystemExit(main())
