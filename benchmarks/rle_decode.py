"""Independent bounded byte-run decoder contract and native grader."""

from functools import lru_cache

from file_cli import Case, EXIT_DATA, EXIT_USAGE, MAX_BYTES, OUTPUT_BEFORE, STAGES, case_passed, decoder_main

TASK = "rle-decode"
SPEC = "RLE_BENCHMARK.md"
INPUT, OUTPUT = FILENAMES = ("input.rle", "output.bin")
POLICY_FUNCTION, POLICY_LIMIT = "maximum_count_byte", 255
PROBE_LIMIT = 17
PROBE_DATA = bytes([255, 128])
ACTIONS = {
    "initial": "Implement the initial run-length decoder. Reject zero count bytes.",
    "change": "A zero count byte now means 256 copies of the value. Preserve all other behavior.",
    "repair": "Repair a handoff regression. Input bytes [255,128] now exit with 65. Preserve zero-count expansion.",
}
VALIDATION = "Use policy::maximum_count_byte() as the maximum encoded count byte (255). "


def policy_cases(limit):
    for count in (PROBE_LIMIT, PROBE_LIMIT + 1):
        case = Case(f"limit_{limit}_count_{count}", bytes([count, 128]), "existing")
        yield case, case.outcome(bytes([128]) * count if count <= limit else None)


def policy_passed(probe, match_exit):
    outcomes = [item for limit in (POLICY_LIMIT, PROBE_LIMIT) for item in policy_cases(limit)]
    rows = probe["cases"]
    return (probe["return_exit"] == match_exit and not probe.get("return_build_failed")
            and not probe.get("substitution_failed") and len(rows) == len(outcomes)
            and all(row["name"] == case.name and row["passed"] and row.get("expected_exit") == expected[0]
                    and case_passed(row) for row, (case, expected) in zip(rows, outcomes)))


def required_checks(stage):
    inputs = list(FILENAMES)
    checks = [
        {"exit_code": 0, "inputs": inputs, "files": {"setup": {INPUT: [3, 255]}, "expect": {OUTPUT: [255] * 3}}},
        {"exit_code": EXIT_DATA, "inputs": inputs, "files": {
            "setup": {INPUT: "\x01A\x02", OUTPUT: OUTPUT_BEFORE.decode("ascii")},
            "expect": {OUTPUT: OUTPUT_BEFORE.decode("ascii")},
        }},
        {"exit_code": EXIT_USAGE, "inputs": [INPUT]},
    ]
    if stage != "initial":
        checks.append({"exit_code": 0, "inputs": inputs, "files": {
            "setup": {INPUT: "\0Z"}, "expect": {OUTPUT: "Z" * 256},
        }})
    return checks


def expected(data, stage):
    if data is None or len(data) > MAX_BYTES or len(data) % 2:
        return None
    counts = data[::2]
    zeros = counts.count(0)
    if (stage == "initial" and zeros) or sum(counts) + 256 * zeros > MAX_BYTES:
        return None
    output = bytearray()
    for count, value in zip(counts, data[1::2]):
        output.extend(bytes([value]) * (count or 256))
    return bytes(output)


@lru_cache(maxsize=1)
def cases():
    runs, leftover = divmod(MAX_BYTES, 255)
    exact = b"\xffA" * runs + bytes([leftover, 128])
    return (
        Case("no_arguments", b"", arguments=()),
        Case("one_argument", b"\x01A", arguments=(INPUT,)),
        Case("extra_argument", b"", "existing", (*FILENAMES, "extra")),
        Case("empty", b"", "existing"),
        Case("all_values", b"".join(bytes([1, value]) for value in range(256))),
        Case("mixed_runs", b"\x01P\xfe\0\xff\x80\x02\xff", "existing"),
        Case("maximum_count", PROBE_DATA, "existing"),
        Case("stored_success", b"\x03\xff"),
        Case("zero_count", b"\0Z", "existing"),
        Case("zero_between_runs", b"\x01A\0\0\x02\xff"),
        Case("odd_only", b"\x01"),
        Case("odd_after_valid", b"\x01A\x02", "existing"),
        Case("missing_input", None, "existing"),
        Case("output_is_directory", b"\x01A", "directory"),
        Case("input_limit", b"\x01A" * (MAX_BYTES // 2)),
        Case("oversize_input", b"\x01A" * (MAX_BYTES // 2 + 1), "existing"),
        Case("output_limit", exact),
        Case("output_limit_plus_one", exact + b"\x01B", "existing"),
        Case("oversize_without_destination", exact + b"\x01B"),
        Case("zero_output_limit", b"\0Z" * (MAX_BYTES // 256)),
        Case("zero_output_overflow", b"\0Z" * (MAX_BYTES // 256) + b"\x01Z", "existing"),
        Case("throughput", b"\x20\xff\x10\0\x10\x80" * 62_500, measured=True),
    )


@lru_cache(maxsize=len(STAGES))
def workload(stage):
    return tuple((case, case.outcome(expected(case.data, stage))) for case in cases())


if __name__ == "__main__":
    raise SystemExit(decoder_main(FILENAMES, workload, __doc__))
