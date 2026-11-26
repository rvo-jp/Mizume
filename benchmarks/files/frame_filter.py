"""Independent native CLI grader for selecting length-prefixed binary records."""

from functools import lru_cache

from benchmarks.files.file_cli import Case, EXIT_DATA, EXIT_USAGE, MAX_BYTES, OUTPUT_BEFORE, STAGES, grader_main


TASK = "frame-filter"
SPEC = "FRAME_BENCHMARK.md"
INPUT, OUTPUT = FILENAMES = ("frames.bin", "selected.bin")
POLICY_FUNCTION, POLICY_LIMIT = "maximum_payload_bytes", 240
PROBE_LIMIT = 17
ACTIONS = {
    "initial": "Extract records of type 1.",
    "change": "Extract type 2 as well as type 1, in the original order.",
    "repair": "Restore the handoff: it rejects a complete type 1 record with 240 payload bytes. Preserve type 2.",
}
VALIDATION = "Use the supplied policy::maximum_payload_bytes() for every record. "


def frame(tag, data):
    return bytes((tag, len(data))) + data


PROBE_DATA = frame(1, bytes(range(POLICY_LIMIT)))


def expected(data, stage):
    if data is None or len(data) > MAX_BYTES:
        return None
    selected = (1,) if stage == "initial" else (1, 2)
    offset = 0
    result = bytearray()
    while offset < len(data):
        if offset + 2 > len(data):
            return None
        tag, size = data[offset:offset + 2]
        end = offset + 2 + size
        if size > POLICY_LIMIT or end > len(data):
            return None
        if tag in selected:
            result.extend(data[offset + 1:end])
        offset = end
    return bytes(result)


def required_checks(stage):
    args = list(FILENAMES)
    original = OUTPUT_BEFORE.decode("ascii")
    checks = [
        {"exit_code": 0, "inputs": args, "files": {"setup": {INPUT: [7, 0, 1, 2, 0, 255]},
                                                  "expect": {OUTPUT: [2, 0, 255]}}},
        {"exit_code": EXIT_DATA, "inputs": args, "files": {"setup": {INPUT: [1, 0, 7, 1], OUTPUT: original},
                                                          "expect": {OUTPUT: original}}},
        {"exit_code": EXIT_USAGE, "inputs": [INPUT]},
    ]
    if stage != "initial":
        checks.append({"exit_code": 0, "inputs": args, "files": {
            "setup": {INPUT: [2, 1, 128, 1, 0]}, "expect": {OUTPUT: [1, 128, 0]},
        }})
    return checks


def policy_cases(limit):
    for size in (PROBE_LIMIT, PROBE_LIMIT + 1):
        payload = bytes(range(size))
        case = Case(f"limit_{limit}_size_{size}", frame(1, payload), "existing")
        yield case, case.outcome(bytes([size]) + payload if size <= limit else None)


@lru_cache(maxsize=1)
def cases():
    block = frame(7, bytes(126))
    exact = block * (MAX_BYTES // len(block))
    batch = frame(1, bytes(range(128))) + frame(7, bytes(range(64))) + frame(2, bytes(range(32)))
    return (
        Case("no_arguments", b"", arguments=()), Case("one_argument", b"", arguments=(INPUT,)),
        Case("extra_argument", b"", "existing", (*FILENAMES, "extra")), Case("empty", b"", "existing"),
        Case("only_ignored", frame(255, b"abc")), Case("empty_records", bytes([1, 0, 7, 0, 2, 0, 1, 0])),
        Case("stored_binary", bytes([7, 0, 1, 2, 0, 255])),
        Case("interleaved", frame(2, b"\x80") + frame(1, b"") + frame(7, b"zero") + frame(2, b"\xff\0"), "existing"),
        Case("maximum_payload", PROBE_DATA, "existing"), Case("oversize_selected", frame(1, bytes(241))),
        Case("oversize_ignored", frame(1, b"ok") + frame(7, bytes(241)), "existing"),
        Case("incomplete_header", frame(1, b"ok") + b"\xff", "existing"),
        Case("incomplete_selected", frame(1, b"ok") + bytes([1, 2, 255])),
        Case("incomplete_ignored", bytes([1, 0, 7, 1]), "existing"),
        Case("missing_input", None, "existing"), Case("output_is_directory", frame(1, b"a"), "directory"),
        Case("exact_input_limit", exact, "existing"),
        Case("one_over_input_limit", exact[:-len(block)] + frame(7, bytes(127)), "existing"),
        Case("throughput", batch * 4096, measured=True),
    )


@lru_cache(maxsize=len(STAGES))
def workload(stage):
    return tuple((case, case.outcome(expected(case.data, stage))) for case in cases())


if __name__ == "__main__":
    raise SystemExit(grader_main(FILENAMES, workload, __doc__))
