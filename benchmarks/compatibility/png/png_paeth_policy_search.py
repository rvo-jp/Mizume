"""Compare bounded synthesis with native exhaustive choice under the same Paeth skeleton."""

from argparse import ArgumentParser
from hashlib import sha256
from itertools import product
import json
import os
from pathlib import Path
import platform
from statistics import median
from subprocess import check_output, run
from tempfile import TemporaryDirectory
from time import monotonic

from benchmarks.compatibility.png.png_paeth_holes import attempt
from benchmarks.compatibility.png.png_paeth_recovery_controls import CPP, RUST, full_domain
from benchmarks.compatibility.png.png_paeth_selection import VALUES, c_export, decode_predictor, reference
from benchmarks.native.native_format import SHARED_COMPILER_OPTIONS, library_name


def configurable(source, *, cpp):
    # The reference source's fixed decisions become three independent choices.
    # Preserve its low-byte normalization, which makes the input space finite.
    original = ("if (b < c || b == c)", "if (a <= b && a <= c)") if cpp else (
        "if b < c || b == c", "if a <= b && a <= c",
    )
    above = "b < c || (b == c && (mask & 1) != 0)"
    left = "(a < b || (a == b && (mask & 2) != 0)) && (a < c || (a == c && (mask & 4) != 0))"
    for fixed, choice in zip(original, (above, left), strict=True):
        assert source.count(fixed) == 1
        source = source.replace(fixed, f"if ({choice})" if cpp else f"if {choice}")
    if cpp:
        return source.replace('extern "C" int32_t paeth(', 'static int32_t choose(', 1).replace(
            "int32_t diagonal) {", "int32_t diagonal, uint32_t mask) {", 1)
    return source.replace('#[unsafe(no_mangle)]\npub extern "C" fn paeth(', 'fn choose(', 1).replace(
        "diagonal: i32) -> i32 {", "diagonal: i32, mask: u32) -> i32 {", 1)


def export(symbol, mask, *, cpp):
    if cpp:
        return (f'extern "C" int32_t {symbol}(int32_t a, int32_t b, int32_t c) '
                f'{{ return choose(a, b, c, {mask}); }}\n')
    return (f'#[unsafe(no_mangle)]\npub extern "C" fn {symbol}(a: i32, b: i32, c: i32) -> i32 '
            f'{{ choose(a, b, c, {mask}) }}\n')


def source_trial(root, arm, exhaustive, expected):
    root.mkdir()
    cpp = arm == "cpp"
    compiler = ["clang++", "-std=c++20", "-O2", *SHARED_COMPILER_OPTIONS] if cpp else [
        "rustc", "--edition=2024", "--crate-type=cdylib", "-O",
    ]
    source = root / ("paeth.cpp" if cpp else "paeth.rs")
    template = configurable(CPP if cpp else RUST, cpp=cpp)

    def build(name, symbols):
        source.write_text(template + "".join(export(symbol, mask, cpp=cpp) for symbol, mask in symbols))
        library = root / library_name(name)
        run([*compiler, source, "-o", library], check=True, capture_output=True, timeout=30)
        return library

    start = monotonic()
    candidates = [(f"policy_{mask}", mask) for mask in range(8)]
    library = build("candidates", candidates)
    mismatches = [exhaustive(c_export(library, symbol)) for symbol, _ in candidates]
    passing = [mask for mask, failed in enumerate(mismatches) if not failed]
    assert passing == [5, 7]
    selected = monotonic()
    artifact = build("paeth", [("paeth", passing[0])])
    published = monotonic()
    actual = c_export(artifact)
    assert exhaustive(actual) == 0 and all(actual(*values) == out for values, out in expected.items())
    return dict(seconds=selected - start, publication_seconds=published - selected,
                independent_check_seconds=monotonic() - published, passing=passing, mismatches=mismatches,
                native_artifact_sha256=sha256(artifact.read_bytes()).hexdigest())


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--repetitions", type=int, default=5)
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("provide a positive number of repetitions")
    binary = args.binary.resolve()
    arms = ("mizume", "cpp", "rust")
    rows = {arm: [] for arm in arms}
    with TemporaryDirectory(prefix="mizume-paeth-policy-") as directory:
        root = Path(directory).resolve()
        decoder, libpng = reference(root)
        exhaustive = full_domain(root)
        expected = {inputs: decode_predictor(decoder, *inputs) for inputs in product(VALUES, repeat=3)}
        for index in range(args.repetitions):
            for arm in arms[index % len(arms):] + arms[:index % len(arms)]:
                work = root / f"{arm}-{index}"
                trial = attempt(binary, work, exhaustive, expected, exercise=False, require_unique_result=True,
                                time_publication=True) if arm == "mizume" else source_trial(
                                    work, arm, exhaustive, expected)
                rows[arm].append(trial)
    phases = ("seconds", "publication_seconds", "independent_check_seconds")
    medians = {arm: {phase: median(row[phase] for row in trials) for phase in phases}
               for arm, trials in rows.items()}
    tools = {label: check_output([command, flag], text=True, timeout=15).splitlines()[0]
             for label, command, flag in [("cpp", "clang++", "--version"), ("rust", "rustc", "--version"),
                                           ("solver", os.environ.get("MIZUME_Z3", "z3"), "-version")]}
    print(json.dumps(dict(host=platform.platform(), tool_versions=tools, libpng=libpng,
                          mizume_sha256=sha256(binary.read_bytes()).hexdigest(), png_checks=len(expected),
                          exhaustive_inputs=256**3, medians=medians, trials=rows), indent=2))


if __name__ == "__main__":
    main()
