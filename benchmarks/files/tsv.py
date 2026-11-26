"""Independent native CLI grader for the TSV file-processing benchmark."""

import argparse
from functools import lru_cache
import io
import json
from pathlib import Path
import re
import tempfile

from benchmarks.files import file_cli
from benchmarks.files.file_cli import EXIT_DATA, MAX_BYTES, OUTPUT_BEFORE, STAGES


KEYS = b"ABCD"
ROW = re.compile(rb"([A-D])\t(0|[1-9][0-9]{0,2})")
FILENAMES = ("input.tsv", "output.tsv")
TASKS = ("tsv-sum", "tsv-count")


def expected(data, *, task, stage):
    if len(data) > MAX_BYTES:
        return None
    totals = dict.fromkeys(KEYS, 0)
    for line in io.BytesIO(data):
        if line.endswith(b"\n"):
            line = line[:-1]
            if stage != "initial" and line.endswith(b"\r"):
                line = line[:-1]
        match = ROW.fullmatch(line)
        if match is None:
            return None
        key, amount = match.groups()
        totals[key[0]] += int(amount) if task == "tsv-sum" else 1
    return b"".join(bytes([key]) + f"\t{total}\n".encode("ascii") for key, total in totals.items())


class Case(file_cli.Case):
    @lru_cache(maxsize=256)
    def outcomes(self, task, stage):
        output = expected(self.data, task=task, stage=stage) if self.data is not None else None
        return self.outcome(output)


@lru_cache(maxsize=1)
def cases():
    return (
        Case("no_arguments", b"A\t1\n", arguments=()),
        Case("extra_argument", b"A\t1\n", "existing", ("input.tsv", "output.tsv", "extra")),
        Case("empty", b""),
        Case("mixed_keys", b"D\t9\nA\t12\nB\t0\nA\t8\n", "existing"),
        Case("unterminated_final_row", b"C\t999"),
        Case("hundreds", b"D\t100\nA\t999\nD\t99\n"),
        Case("crlf_and_lf", b"A\t4\r\nD\t50\nD\t7\r\nB\t21", "existing"),
        Case("bare_cr", b"A\t1\r", "existing"),
        Case("invalid_key", b"E\t3\n"),
        Case("blank_row", b"B\t9\n\n"),
        Case("bad_separator", b"D 7\n"),
        Case("leading_zero", b"B\t007\n", "existing"),
        Case("negative_value", b"D\t-1\n", "existing"),
        Case("out_of_range", b"A\t2\nD\t1000\n", "existing"),
        Case("embedded_nul", b"C\t2\x00\n", "existing"),
        Case("non_ascii", b"C\t\xff\n"),
        Case("missing_input", None, "existing"),
        Case("output_is_directory", b"A\t9\n", "directory"),
        Case("input_limit", b"A\t0\n" * (MAX_BYTES // 4)),
        Case("oversize_input", b"A\t0\n" * (MAX_BYTES // 4) + b"A", "existing"),
        Case("throughput", b"A\t999\nC\t100\nB\t0\nD\t87\n" * 120_000, measured=True),
    )


def exercise(executable, directory, case, outcome):
    return file_cli.exercise(executable, directory, case, outcome, FILENAMES)


@lru_cache(maxsize=len(STAGES) * len(TASKS))
def workload(task, stage):
    return tuple((case, case.outcomes(task, stage)) for case in cases())


def grade(executable, workspace, *, task, stage, repetitions=7, audit_output_writes=False):
    return file_cli.grade(executable, workspace, workload(task, stage), FILENAMES, repetitions,
                          audit_output_writes=audit_output_writes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--task", choices=TASKS, default=TASKS[0])
    parser.add_argument("--stage", choices=STAGES, default=STAGES[0])
    parser.add_argument("--audit-output-writes", action="store_true", help="also check output preservation if writes are limited")
    args = parser.parse_args()
    executable = args.executable.resolve()
    if not executable.is_file():
        parser.error("executable does not exist")
    with tempfile.TemporaryDirectory(prefix="mizume-tsv-grade-") as workspace:
        result = grade(executable, Path(workspace), task=args.task, stage=args.stage,
                       audit_output_writes=args.audit_output_writes)
    print(json.dumps(result, indent=2))
    return 0 if result["passed"] and (not args.audit_output_writes or result["output_write_probe"]["passed"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
