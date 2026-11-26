"""Independent native CLI grader for binary byte frequencies and rank ordering."""

from collections import Counter
from functools import lru_cache

from benchmarks.files.file_cli import Case, EXIT_IO, EXIT_USAGE, OUTPUT_BEFORE, STAGES, grader_main


TASK = "byte-histogram"
SPEC = "HISTOGRAM_BENCHMARK.md"
INPUT, OUTPUT = FILENAMES = ("input.bin", "counts.tsv")
POLICY_FUNCTION, POLICY_LIMIT = "maximum_input_bytes", 1_048_576
PROBE_LIMIT = 17
PROBE_DATA = b"\x80" * POLICY_LIMIT
ACTIONS = {
    "initial": "Implement a byte frequency report in ascending byte order.",
    "change": "Rank rows by decreasing frequency, breaking ties by increasing byte value.",
    "repair": "Restore the handoff: a file of 1,048,576 bytes of 0x80 now exits with 65. Preserve ranking.",
}
VALIDATION = "Use the supplied policy::maximum_input_bytes() to validate the input size. "


def graph_metrics(graph, persisted_bytes):
    nodes = graph["nodes"].values()
    return {
        "persisted_bytes": persisted_bytes,
        "nodes": len(nodes),
        "repeated_arrays": sum(node["kind"] == "array" and node.get("repeat") is not None for node in nodes),
        "repeated_files": sum(isinstance(content, dict) and content.keys() == {"byte", "count"}
                              for node in nodes if node["kind"] == "requirement"
                              for files in node.get("files", {}).values() for content in files.values()),
    }


def expected(data, stage):
    if data is None or len(data) > POLICY_LIMIT:
        return None
    counts = Counter(data)
    ordered = sorted(counts) if stage == "initial" else sorted(counts, key=lambda value: (-counts[value], value))
    return b"".join(f"{value}\t{counts[value]}\n".encode("ascii") for value in ordered)


def required_checks(stage):
    args = list(FILENAMES)
    checks = [
        {"exit_code": 0, "inputs": args, "files": {"setup": {INPUT: [255, 0]}, "expect": {OUTPUT: "0\t1\n255\t1\n"}}},
        {"exit_code": EXIT_USAGE, "inputs": [INPUT]},
        {"exit_code": EXIT_IO, "inputs": args, "files": {"setup": {OUTPUT: OUTPUT_BEFORE.decode("ascii")},
                                                       "expect": {OUTPUT: OUTPUT_BEFORE.decode("ascii")}}},
    ]
    if stage != "initial":
        checks.append({"exit_code": 0, "inputs": args, "files": {
            "setup": {INPUT: [1, 255, 255]}, "expect": {OUTPUT: "255\t2\n1\t1\n"},
        }})
    return checks


def policy_cases(limit):
    for count in (PROBE_LIMIT, PROBE_LIMIT + 1):
        case = Case(f"limit_{limit}_count_{count}", b"\x80" * count, "existing")
        yield case, case.outcome(f"128\t{count}\n".encode("ascii") if count <= limit else None)


@lru_cache(maxsize=1)
def cases():
    return (
        Case("no_arguments", b"", arguments=()), Case("one_argument", b"x", arguments=(INPUT,)),
        Case("extra_argument", b"x", "existing", (*FILENAMES, "extra")),
        Case("empty_absent", b""), Case("empty_existing", b"", "existing"),
        Case("single_nul", b"\0"), Case("tie_high_low", bytes([255, 0])),
        Case("rank_change", bytes([1, 255, 255]), "existing"),
        Case("ties_in_two_groups", bytes([3, 2, 1, 0, 3, 2])),
        Case("all_once_reverse", bytes(reversed(range(256)))),
        Case("decimal_boundaries", b"\xff" * 9 + b"\x09" * 10 + b"\x0a" * 99 + b"\x64" * 100),
        Case("missing_input", None, "existing"), Case("output_is_directory", b"x", "directory"),
        Case("just_below_limit", PROBE_DATA[:-1]), Case("exact_limit", PROBE_DATA, "existing"),
        Case("oversize_existing", PROBE_DATA + b"x", "existing"), Case("oversize_absent", PROBE_DATA + b"x"),
        Case("throughput", (bytes(range(256)) + b"\xff" * 256) * 2048, measured=True),
    )


@lru_cache(maxsize=len(STAGES))
def workload(stage):
    return tuple((case, case.outcome(expected(case.data, stage))) for case in cases())


if __name__ == "__main__":
    raise SystemExit(grader_main(FILENAMES, workload, __doc__))
