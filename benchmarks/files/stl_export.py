"""Compare checked export with one input read and with staged-file validation."""

from argparse import ArgumentParser
from io import BytesIO
import json
from pathlib import Path
import resource
import signal
from statistics import median
from subprocess import check_output as read_command_output, run
from tempfile import TemporaryDirectory, TemporaryFile

from benchmarks.files.components import publish_component
from benchmarks.files.stl_check import controls, digest, reference
from benchmarks.native.native_process import measured
from benchmarks.support import ROOT


OLD_DESTINATION = b"previously accepted"
COMPONENT = ROOT / "apps/stl-export/export.component.json"


def limit_writes():
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (100, 100))


def check_output(program, source, destination, expected, **options):
    status, diagnostic = expected
    destination.write_bytes(OLD_DESTINATION)
    before = sorted(destination.parent.iterdir())
    result = run([*program, source, destination], capture_output=True, timeout=20, **options)
    assert result.returncode == status, (program, expected, result)
    assert not result.stdout, (program, result.stdout)
    assert (json.loads(result.stderr) if result.stderr else None) == diagnostic, (program, result)
    assert sorted(destination.parent.iterdir()) == before, (program, before)
    return destination.read_bytes()


def validate_controls(directory, programs):
    fixture = directory / "case.stl"
    destination = directory / "published.stl"
    for contents in controls().values():
        status, payload = reference(BytesIO(contents))
        diagnostic = payload if status != 0 else None
        expected_file = contents if status == 0 else OLD_DESTINATION
        fixture.write_bytes(contents)
        for program in programs:
            assert check_output(program, fixture, destination, (status, diagnostic)) == expected_file
            assert check_output(program, "-", destination, (status, diagnostic),
                                input=contents) == expected_file
            assert fixture.read_bytes() == contents
    for program in programs:
        io_error = (74, {"error":"io_failed"})
        assert check_output(program, directory / "absent.stl", destination, io_error) == OLD_DESTINATION
        contents = controls()["valid"]
        fixture.write_bytes(contents)
        assert check_output(program, fixture, destination, io_error,
                            preexec_fn=limit_writes) == OLD_DESTINATION


def trials(source, expected_digest, programs, destination, rounds):
    samples = []
    names = list(programs)
    for round in range(rounds + 1):
        first = round % len(names)
        for name in names[first:] + names[:first]:
            destination.write_bytes(OLD_DESTINATION)
            with TemporaryFile() as output, TemporaryFile() as errors:
                command = [*programs[name], source, destination]
                exit_code, usage = measured(command, stdout=output, stderr=errors, timeout=45)
                output.seek(0)
                errors.seek(0)
                assert exit_code == 0 and not output.read() and not errors.read(), command
            assert digest(destination) == expected_digest, command
            if round:
                samples.append(dict(round=round, program=name,
                                    cpu_seconds=usage["user_seconds"] + usage["system_seconds"],
                                    wall_seconds=usage["wall_ns"] / 1e9, rss_bytes=usage["max_rss_bytes"]))
    medians = {
        name: {field: median(row[field] for row in samples if row["program"] == name)
               for field in ("cpu_seconds", "wall_seconds", "rss_bytes")}
        for name in names
    }
    return dict(medians=medians, trials=samples)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--rust", required=True, type=Path)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--rounds", default=9, type=int)
    parser.add_argument("--byte-revision", required=True)
    parser.add_argument("--previous-compiler", type=Path)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds must be positive")
    if digest(args.input) != args.sha256:
        parser.error("the input does not match the approved SHA-256")
    with args.input.open("rb") as source:
        status, payload = reference(source)
    assert status == 0, payload
    with TemporaryDirectory(prefix="mizume-binary-export-") as temporary:
        directory = Path(temporary).resolve()
        receipt = publish_component(args.binary.resolve(strict=True), directory / "export.spg.json", COMPONENT)
        rust = args.rust.resolve(strict=True)
        byte = directory / "source/stl-export/export.component.json"
        byte.parent.mkdir(parents=True)
        byte.write_bytes(read_command_output(
            ["git", "show", f"{args.byte_revision}:apps/stl-export/export.component.json"], cwd=ROOT))
        baseline = directory / "baseline"
        baseline.mkdir()
        baseline_receipt = publish_component(args.binary.resolve(strict=True), baseline / "export.spg.json", byte)
        programs = {
            "mizume_fixed_blocks": [directory / COMPONENT.parent.name],
            "mizume_byte": [baseline / COMPONENT.parent.name],
            "rust_one_pass": [rust, "one-pass"],
            "rust_two_passes": [rust, "stage-then-check"],
        }
        if args.previous_compiler:
            previous = directory / "previous"
            previous.mkdir()
            publish_component(args.previous_compiler.resolve(strict=True), previous / "export.spg.json", COMPONENT)
            programs["previous_compiler"] = [previous / COMPONENT.parent.name]
        validate_controls(directory, programs.values())
        evidence = trials(args.input, args.sha256, programs, directory / "published.stl", args.rounds)
        result = dict(input_bytes=args.input.stat().st_size, input_sha256=args.sha256, **payload,
                      format_controls=list(controls()), io_controls=["missing_file", "file_size_limit"],
                      native_cases={"fixed_blocks": len(receipt["verified_requirements"]),
                                    "byte_fold": len(baseline_receipt["verified_requirements"])},
                      programs={name: digest(command[0]) for name, command in programs.items()}, **evidence)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
