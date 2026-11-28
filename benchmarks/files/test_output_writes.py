"""Differentiate a checked I/O error from preserving the published output."""

import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from benchmarks.files import file_cli
from benchmarks.files import file_report
from benchmarks.files import rle_decode
from benchmarks.support import ROOT, regression_binary, submit


class OutputWriteTests(unittest.TestCase):
    def test_native_decoder_preserves_destinations_under_file_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            graph = root / "solution.spg.json"
            executable = root / "program"
            ops = map(json.loads, (ROOT / "examples/rle.jsonl").read_text().splitlines())
            submit(regression_binary(), graph, [
                *(op for op in ops if op["op"] not in {"verify", "compile"}),
                {"op": "compile", "output": str(executable)},
            ])
            workload = rle_decode.workload("repair")
            probe = file_cli.output_write_probe(executable, root, workload, rle_decode.FILENAMES)
            self.assertTrue(file_report.checked_output_write_probe(probe, workload)["passed"])
            self.assertEqual([row["exit"] for row in probe["cases"]], [0, 74, 0, 74])
            self.assertIsNone(probe["cases"][1]["observed_output_bytes"])
            self.assertEqual(probe["cases"][3]["observed_output_bytes"], len(file_cli.OUTPUT_BEFORE))
            with self.assertRaises(ValueError):
                file_report.checked_output_write_probe({**probe, "cases": probe["cases"][:-1]}, workload)
            probe["cases"][3]["observed_output_bytes"] = 4
            with self.assertRaises(ValueError):
                file_report.checked_output_write_probe(probe, workload)

    def test_returning_io_error_with_a_partial_file_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src, exe = root / "copy.c", root / "copy"
            src.write_text("""
#include <stdio.h>
int main(int argc, char **argv) {
    if (argc != 3) return 64;
    FILE *out = fopen(argv[2], "wb");
    if (!out) return 74;
    int wrote = fputs("abcdefgh", out) >= 0;
    int closed = fclose(out) == 0;
    return wrote && closed ? 0 : 74;
}
""")
            subprocess.run(["clang", "-std=c17", src, "-o", exe], check=True)
            case = file_cli.Case("eight", b"input")
            workload = [(case, case.outcome(b"abcdefgh"))]
            probe = file_cli.output_write_probe(exe, root, workload, ("input", "output"))
            self.assertFalse(file_report.checked_output_write_probe(probe, workload)["passed"])
            self.assertEqual([row["exit"] for row in probe["cases"]], [0, 74, 0, 74])
            self.assertEqual([row["passed"] for row in probe["cases"]], [True, False, True, False])
            self.assertEqual([row["observed_output_bytes"] for row in probe["cases"]], [8, 4, 8, 4])
