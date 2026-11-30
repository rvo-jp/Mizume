"""Compare one-pass PNG publication with a Rust staged-file control."""

from argparse import ArgumentParser
from io import BytesIO
import json
import os
from pathlib import Path
from statistics import median
from subprocess import run
from tempfile import TemporaryDirectory, TemporaryFile
from unittest.mock import patch

from benchmarks.files.components import publish_component
from benchmarks.files.png_chunks import controls, digest, record, reference
from benchmarks.files.png_native_crc import APPROVAL, linked_libraries, matching_archives
from benchmarks.files.stl_export import limit_writes
from benchmarks.native.native_process import measured
from benchmarks.support import ROOT

COMPONENT = ROOT / "apps/png-export/export.component.json"
PREVIOUS = b"previous accepted bytes"


def check_destinations(folder, programs):
    source = folder / "case.png"
    destination = folder / "result.png"
    planned = list(folder.iterdir())
    for name, content in controls().items():
        source.write_bytes(content)
        status, observation = reference(BytesIO(content))
        for label, command in programs.items():
            for argument, options in ((source, {}), ("-", {"input": content})):
                destination.write_bytes(PREVIOUS)
                result = run([*command, argument, destination], capture_output=True,
                             timeout=15, **options)
                payload, quiet = ((result.stdout, result.stderr) if status == 0
                                  else (result.stderr, result.stdout))
                assert result.returncode == status and not quiet, (label, name, result)
                assert json.loads(payload) == observation, (label, name, result)
                assert destination.read_bytes() == (content if status == 0 else PREVIOUS), (label, name)
                assert set(folder.iterdir()) == {*planned, source, destination}, (label, name)
        assert source.read_bytes() == content, name
    # Choose a valid input that exceeds 100 bytes without relying on report length.
    valid = controls()["valid"]
    source.write_bytes(valid[:-12] + record(b"vpAg", bytes(250)) + valid[-12:])
    for label, command in programs.items():
        destination.write_bytes(PREVIOUS)
        result = run([*command, source, destination], capture_output=True, timeout=15,
                     preexec_fn=limit_writes, restore_signals=False)
        assert (result.returncode, result.stdout, json.loads(result.stderr)) == (
            74, b"", {"error": "io_failed"}), (label, result)
        assert destination.read_bytes() == PREVIOUS, label
        assert set(folder.iterdir()) == {*planned, source, destination}, label


def trial(program, source, destination, sha256, observation):
    destination.write_bytes(PREVIOUS)
    with TemporaryFile() as output, TemporaryFile() as errors:
        status, usage = measured([*program, source, destination], stdout=output, stderr=errors,
                                 timeout=45)
        output.seek(0)
        errors.seek(0)
        assert status == 0 and not errors.read() and json.load(output) == observation, program
    assert digest(destination) == sha256, program
    return {
        "cpu_ms": (usage["user_seconds"] + usage["system_seconds"]) * 1000,
        "wall_ms": usage["wall_ns"] / 1_000_000,
        "rss_bytes": usage["max_rss_bytes"],
    }


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--rust", type=Path, required=True)
    parser.add_argument("--archives", type=Path, required=True)
    parser.add_argument("--pin", required=True)
    parser.add_argument("--input", nargs=2, action="append", required=True, metavar=("PNG", "SHA256"))
    parser.add_argument("--rounds", type=int, default=15)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("rounds must be positive")
    archives = args.archives.resolve(strict=True)
    if not matching_archives(archives, args.pin):
        parser.error("the pinned archive and libz.a must have the same supplied SHA-256")
    compiler = args.binary.resolve(strict=True)
    rust = args.rust.resolve(strict=True)
    with TemporaryDirectory(prefix="mizume-png-publication-") as temporary:
        folder = Path(temporary).resolve()
        with patch.dict(os.environ, {APPROVAL: args.pin, "MIZUME_NATIVE_ARCHIVES": str(archives)}):
            receipt = publish_component(compiler, folder / "export.spg.json", COMPONENT)
        assert receipt["crc32"]["archive_sha256"] == args.pin, receipt
        mizume = folder / COMPONENT.parent.name
        libraries = {target: linked_libraries(binary) for target, binary in (("mizume", mizume), ("rust", rust))}
        programs = {
            "mizume_one_pass_zlib": [mizume],
            "rust_one_pass_zlib": [rust, "one-pass-zlib"],
            "rust_stage_then_check_zlib": [rust, "stage-then-check-zlib"],
            "rust_one_pass_crc32fast": [rust, "one-pass-crc32fast"],
        }
        check_destinations(folder, programs)
        programs["rust_filesystem_copy_zlib"] = [rust, "filesystem-copy-zlib"]
        rows = []
        for filename, expected_sha in args.input:
            source = Path(filename).resolve(strict=True)
            if digest(source) != expected_sha:
                parser.error(f"unexpected SHA-256 for {source.name}")
            with source.open("rb") as stream:
                status, observation = reference(stream)
            assert status == 0, observation
            names = list(programs)
            samples = {name: [] for name in names}
            destination = folder / "measured.png"
            for round_number in range(args.rounds + 1):
                first = round_number % len(names)
                for name in names[first:] + names[:first]:
                    metrics = trial(programs[name], source, destination, expected_sha, observation)
                    if round_number:
                        samples[name].append(metrics)
            medians = {
                name: {metric: median(sample[metric] for sample in trials) for metric in trials[0]}
                for name, trials in samples.items()
            }
            rows.append(dict(input=source.name, sha256=expected_sha, bytes=source.stat().st_size,
                             stage_on_input_device=source.stat().st_dev == folder.stat().st_dev,
                             observation=observation, medians=medians, trials=samples))
        print(json.dumps(dict(compiler_sha256=digest(compiler), rust_sha256=digest(rust),
                              exporter_sha256=digest(mizume), spg_sha256=digest(folder / "export.spg.json"),
                              crc32=receipt["crc32"], dynamic_dependencies=libraries,
                              saved_cases=len(receipt["verified_requirements"]),
                              conformance_cases=len(controls()), inputs=rows), indent=2))


if __name__ == "__main__":
    main()
