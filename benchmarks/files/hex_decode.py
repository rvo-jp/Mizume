"""Independent native CLI grader for the hexadecimal decoder benchmark."""

from functools import lru_cache

from benchmarks.files.file_cli import Case, EXIT_DATA, EXIT_USAGE, MAX_BYTES, OUTPUT_BEFORE, STAGES, grader_main, grade as grade_files


FILENAMES = ("input.hex", "output.bin")
TASK = "hex-decode"
SPEC = "HEX_BENCHMARK.md"
POLICY_FUNCTION, POLICY_LIMIT = "maximum_nibble", 15
PROBE_DATA = b"0f"
ACTIONS = {
    "initial": "Implement the initial lowercase-only decoder with the supplied starter policy.",
    "change": "Add uppercase ASCII A through F to the existing decoder. Accept mixed case and preserve all "
              "other behavior.",
    "repair": "Repair a regression observed after the handoff. Valid input 0f now exits with 65. Preserve "
              "uppercase and lowercase decoding and the other requirements.",
}
VALIDATION = "Use policy::maximum_nibble() as the maximum decoded value of each input digit (15). "

LOWERCASE = b"0123456789abcdef"
UPPERCASE = b"ABCDEF"
INPUT, OUTPUT = FILENAMES
BASE_CHECKS = (
    {"exit_code": 0, "inputs": [INPUT, OUTPUT], "files": {"setup": {INPUT: "0041"}, "expect": {OUTPUT: "\0A"}}},
    {"exit_code": EXIT_DATA, "inputs": [INPUT, OUTPUT], "files": {
        "setup": {INPUT: "01g0", OUTPUT: OUTPUT_BEFORE.decode("ascii")}, "expect": {OUTPUT: OUTPUT_BEFORE.decode("ascii")},
    }},
    {"exit_code": EXIT_USAGE, "inputs": [INPUT]},
)
UPPERCASE_CHECK = {"exit_code": 0, "inputs": [INPUT, OUTPUT], "files": {
    "setup": {INPUT: "4A6a"}, "expect": {OUTPUT: "Jj"},
}}


def required_checks(stage):
    return BASE_CHECKS if stage == "initial" else (*BASE_CHECKS, UPPERCASE_CHECK)


def expected(data, stage):
    if data is None or len(data) > MAX_BYTES or len(data) % 2:
        return None
    alphabet = LOWERCASE if stage == "initial" else LOWERCASE + UPPERCASE
    if data.strip(alphabet):
        return None
    return bytes.fromhex(data.decode("ascii"))


@lru_cache(maxsize=1)
def cases():
    return (
        Case("no_arguments", b"00", arguments=()),
        Case("one_argument", b"0041", arguments=(INPUT,)),
        Case("extra_argument", b"00", "existing", (*FILENAMES, "extra")),
        Case("empty", b"", "existing"),
        Case("all_lower_digits", b"0123456789abcdef", "existing"),
        Case("binary_output", b"00ff80fe41000a"),
        Case("stored_success", b"0041"),
        Case("all_upper_digits", b"ABCDEF", "existing"),
        Case("stored_uppercase", b"4A6a"),
        Case("mixed_case", b"aBcDeF02"),
        Case("lower_max_nibble", b"0f", "existing"),
        Case("upper_max_nibble", b"F0", "existing"),
        Case("odd_length", b"abc", "existing"),
        Case("invalid_after_valid_absent_output", b"01020304g0"),
        Case("invalid_after_valid_existing_output", b"01g0", "existing"),
        Case("embedded_nul", b"a1\x00e0b", "existing"),
        Case("non_ascii", b"a1\xc3\xa9"),
        Case("whitespace", b"a1 e f"),
        Case("newline", b"a1ef\r\n", "existing"),
        Case("missing_input", None, "existing"),
        Case("output_is_directory", b"a1", "directory"),
        Case("input_limit", b"0f" * (MAX_BYTES // 2)),
        Case("oversize_input", b"ab" * (MAX_BYTES // 2 + 1), "existing"),
        Case("throughput", b"0123456789abcdef80ff" * 200_000, measured=True),
    )


@lru_cache(maxsize=len(STAGES))
def workload(stage):
    return tuple((case, case.outcome(expected(case.data, stage))) for case in cases())


def grade(executable, workspace, *, stage, repetitions=7):
    return grade_files(executable, workspace, workload(stage), FILENAMES, repetitions)


if __name__ == "__main__":
    raise SystemExit(grader_main(FILENAMES, workload, __doc__))
