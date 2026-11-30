"""Verify a native binary-STL CLI against an independent reader."""

from argparse import ArgumentParser
from hashlib import file_digest
from io import BytesIO
import json
import math
from pathlib import Path
from statistics import median
import struct
from subprocess import run
from tempfile import TemporaryDirectory, TemporaryFile

from benchmarks.files.components import publish_component
from benchmarks.native.native_process import measured
from benchmarks.support import ROOT


COMPONENT = ROOT / "apps/stl-check/stl.component.json"
LIMIT = 1 << 30
HEADER = 84
FACET = 50


def invalid(reason, triangle=None, value=None):
    return 65, {"error": reason, "triangle": triangle, "value": value}


def reference(source):
    header = source.read(HEADER)
    if len(header) != HEADER:
        return invalid("truncated_header")
    triangles, = struct.unpack_from("<I", header, 80)
    if triangles > (LIMIT - HEADER) // FACET:
        return invalid("declared_triangle_limit")
    for index in range(1, triangles + 1):
        facet = source.read(FACET)
        if not facet:
            return invalid("missing_triangle", index)
        if len(facet) != FACET:
            return invalid("truncated_triangle", index)
        for coordinate, value in enumerate(struct.unpack("<12fH", facet)[:12], 1):
            if not math.isfinite(value):
                return invalid("non_finite_value", index, coordinate)
    if source.read(1):
        return invalid("trailing_bytes")
    return 0, {"triangles": triangles}


def signature(triangles):
    return b"solid\n" + bytes(74) + struct.pack("<I", triangles)


def facet():
    return struct.pack("<12fH", 0, -0.0, 1, 0, -0.0, 0, 1, 0, 0, 0, 1, 0, 0x0A00)


def controls():
    triangle = facet()
    nonfinite = triangle[:28] + struct.pack("<I", 0x7F800000) + triangle[32:]
    return {
        "valid": signature(2) + triangle + triangle,
        "truncated_header": signature(1)[:-2],
        "missing_triangle": signature(2) + triangle,
        "short_facet_with_non_finite_value": signature(2) + triangle + nonfinite[:-1],
        "non_finite_value": signature(2) + triangle + nonfinite,
        "trailing_byte": signature(2) + triangle + triangle + b"\n",
        "declared_limit": signature(0xFFFFFFFF),
        "empty": b"",
    }


def check_process(program, arguments, expected, **input_options):
    status, data = expected
    result = run([program, *arguments], capture_output=True, timeout=20, **input_options)
    payload, quiet = (result.stdout, result.stderr) if status == 0 else (result.stderr, result.stdout)
    if result.returncode != status or quiet or json.loads(payload) != data:
        raise ValueError((program, status, data, result))


def validate_controls(directory, programs):
    fixture = directory / "case.stl"
    for source in controls().values():
        expected = reference(BytesIO(source))
        fixture.write_bytes(source)
        for program in programs:
            check_process(program, [fixture], expected)
            check_process(program, ["-"], expected, input=source)


def trials(source, programs, expected, rounds):
    samples = []
    names = list(programs)
    for round in range(rounds + 1):
        first = round % len(names)
        for name in names[first:] + names[:first]:
            with TemporaryFile() as output, TemporaryFile() as errors:
                exit_code, usage = measured([programs[name], source], stdout=output, stderr=errors, timeout=45)
                output.seek(0)
                errors.seek(0)
                assert exit_code == 0 and not errors.read() and json.load(output) == expected[1]
            if round:
                samples.append(dict(round=round, program=name,
                                    cpu_seconds=usage["user_seconds"] + usage["system_seconds"],
                                    wall_seconds=usage["wall_ns"] / 1e9, rss_bytes=usage["max_rss_bytes"]))
    medians = {name: {field: median(row[field] for row in samples if row["program"] == name)
                      for field in ("cpu_seconds", "wall_seconds", "rss_bytes")} for name in programs}
    return dict(medians=medians, trials=samples)


def digest(path):
    with path.open("rb") as file:
        return file_digest(file, "sha256").hexdigest()


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--compare", action="append", default=[], nargs=2, metavar=("NAME", "EXECUTABLE"))
    parser.add_argument("--rounds", type=int, default=7)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds must be positive")
    if digest(args.input) != args.sha256:
        parser.error("the input does not match the approved SHA-256")
    with args.input.open("rb") as input_file:
        expected = reference(input_file)
    if expected[0] != 0:
        raise ValueError(("the measurement input is invalid", expected))
    with TemporaryDirectory(prefix="mizume-stl-proof-") as temporary:
        directory = Path(temporary).resolve()
        receipt = publish_component(args.binary.resolve(strict=True), directory / "stl.spg.json", COMPONENT)
        programs = {"mizume": directory / COMPONENT.parent.name}
        for name, executable in args.compare:
            if name in programs:
                parser.error(f"duplicate comparator: {name}")
            programs[name] = Path(executable).resolve(strict=True)
        validate_controls(directory, programs.values())
        for executable in programs.values():
            with args.input.open("rb") as source:
                check_process(executable, ["-"], expected, stdin=source)
        evidence = trials(args.input, programs, expected, args.rounds)
        report = dict(input_bytes=args.input.stat().st_size, input_sha256=args.sha256,
                      triangles=expected[1]["triangles"],
                      controls=list(controls()), native_cases=len(receipt["verified_requirements"]),
                      programs={name: digest(path) for name,path in programs.items()}, **evidence)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
