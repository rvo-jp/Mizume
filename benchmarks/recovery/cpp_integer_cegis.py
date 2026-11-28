"""Fit the arithmetic fixture with the same counterexample loop using C++ and CBMC."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
import platform
from statistics import median
from subprocess import check_output, run
from tempfile import TemporaryDirectory
from time import monotonic

from benchmarks.native.native_format import SHARED_COMPILER_OPTIONS, library_name
from benchmarks.recovery.complete_integer_holes import grade_library, trial as mizume_trial


ARITHMETIC = r'''
static_assert(sizeof(int) == 4, "requires a 32-bit int");

unsigned approved(int x) {
    if (x < -13) return 4;
    if (x > 25) return 9;
    return (unsigned)x * 3u + 7u;
}

unsigned candidate(int x, int h0, int h1, int h2, int h3, int h4, int h5) {
    unsigned answer = ((unsigned)x + 2u) * (unsigned)h4 + (unsigned)h5;
    if (!(h0 < x)) answer = (unsigned)h2 + 43u;
    if (!(x < h1)) answer = (unsigned)h3 * 2u + 1u;
    return answer;
}
'''
NAMES = tuple(f"h{index}" for index in range(6))
LIMIT = 1024


def verify(cbmc, source, entry, claim):
    result = run([cbmc, "--cpp11", "--function", entry, "--slice-formula", "--sat-solver", "cadical",
                  "--json-ui", "--trace", source.name], cwd=source.parent, capture_output=True,
                 text=True, timeout=15)
    checks = [item for row in json.loads(result.stdout) for item in row.get("result", [])]
    matches = [item for item in checks if item["description"] == claim]
    if len(matches) != 1 or (result.returncode, matches[0]["status"]) not in ((0, "SUCCESS"), (10, "FAILURE")):
        raise ValueError((entry, result.stderr, result.stdout[-4000:]))
    matched, = matches
    assert all(item["status"] in ("SUCCESS", "UNREACHABLE") for item in checks if item is not matched), checks
    if result.returncode == 0:
        return None
    return {step["lhs"]: int(step["value"]["data"]) for step in matched["trace"]
            if step["stepType"] == "assignment" and step.get("lhs") in (*NAMES, "input")}


def all_inputs(cbmc, source, values):
    arguments = ", ".join(map(str, values))
    source.write_text(ARITHMETIC + f'''
extern int nondet_int();
void validate() {{
    int input = nondet_int();
    __CPROVER_assert(candidate(input, {arguments}) == approved(input), "all input results");
}}
''')
    return verify(cbmc, source, "validate", "all input results")


def cpp_trial(cbmc, root, *, regress):
    root.mkdir()
    source = root / "score.cpp"
    witnesses = []
    variables = ", ".join(f"{name} = nondet_int()" for name in NAMES)
    bounds = " && ".join(f"(-{LIMIT} <= {name} && {name} <= {LIMIT})" for name in NAMES)
    args = ", ".join(NAMES)
    start = monotonic()
    for _ in range(32):
        differs = " || ".join(f"candidate({value}, {args}) != approved({value})" for value in witnesses) or "false"
        source.write_text(ARITHMETIC + f'''
extern int nondet_int();
void choose() {{
    int {variables};
    __CPROVER_assume({bounds});
    __CPROVER_assert({differs}, "choose values");
}}
''')
        model = verify(cbmc, source, "choose", "choose values")
        assert model is not None
        values = [model[name] for name in NAMES]
        assert all(-LIMIT <= value <= LIMIT for value in values)
        difference = all_inputs(cbmc, source, values)
        if difference is None:
            break
        witness = difference["input"]
        assert witness not in witnesses
        witnesses.append(witness)
    else:
        raise ValueError("candidate search exceeded 32 iterations")
    elapsed_ms = (monotonic() - start) * 1000
    assert values == [-14, 26, -39, 4, 3, 1], values
    regression = all_inputs(cbmc, source, [values[0] - 1, *values[1:]]) if regress else None
    if regress:
        assert regression == {"input": -14}, regression
    arguments = ", ".join(map(str, values))
    source.write_text(ARITHMETIC + f'extern "C" int score(int x) {{ return (int)candidate(x, {arguments}); }}\n')
    artifact = root / library_name("score")
    run(["clang++", "-std=c++20", "-O2", *SHARED_COMPILER_OPTIONS, source, "-o", artifact],
        capture_output=True, check=True, timeout=20)

    def approved(value):
        if value < -13:
            return 4
        if value > 25:
            return 9
        return value * 3 + 7

    checked = grade_library(artifact, approved, -14)
    return dict(elapsed_ms=elapsed_ms, witnesses=witnesses, native_cases=checked, assignments=values,
                cbmc_invocations=2 * (len(witnesses) + 1), regression=regression,
                artifact_sha256=sha256(artifact.read_bytes()).hexdigest())


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("mizume", type=Path)
    parser.add_argument("cbmc", type=Path)
    parser.add_argument("--repetitions", type=int, default=5)
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("provide a positive number of repetitions")
    mizume, cbmc = args.mizume.resolve(), args.cbmc.resolve()
    trials = {"cpp": [], "mizume": []}
    with TemporaryDirectory(prefix="mizume-cpp-integer-") as directory:
        for index in range(args.repetitions):
            for arm in (("cpp", "mizume") if index % 2 == 0 else ("mizume", "cpp")):
                work = Path(directory).resolve() / f"{arm}-{index}"
                row = cpp_trial(cbmc, work, regress=index == 0) if arm == "cpp" else mizume_trial(
                    mizume, work, "arithmetic", None, tracked=False, control=index == 0)
                trials[arm].append(row)
    medians = {arm: median(row["elapsed_ms"] for row in rows) for arm, rows in trials.items()}
    print(json.dumps(dict(host=platform.platform(), candidate_combinations=(2 * LIMIT + 1)**len(NAMES),
                          tool_versions={"cbmc": check_output([cbmc, "--version"], text=True).strip(),
                                         "cpp": check_output(["clang++", "--version"], text=True).splitlines()[0]},
                          mizume_sha256=sha256(mizume.read_bytes()).hexdigest(),
                          median_ms=medians, trials=trials), indent=2))


if __name__ == "__main__":
    main()
