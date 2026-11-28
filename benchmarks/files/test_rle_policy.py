"""Regression tests for the native RLE repair probes (run from the repository root)."""

import json
from pathlib import Path
import tempfile
import unittest

from benchmarks.agents.compare import ARTIFACTS, MATCH_EXIT, MISMATCH_EXIT
from benchmarks.support import ROOT, regression_binary, run, submit
from benchmarks.files import file_cli
from benchmarks.files import rle_decode
from benchmarks.files.tsv_compare import build, policy_return, repair_policy_probe, write_policy


class RepairPolicyTests(unittest.TestCase):
    binary = regression_binary()

    def test_text_policy_compares_all_32_bits(self):
        for arm in ("rust", "cpp"):
            for value, code in ((255, MATCH_EXIT), (511, MISMATCH_EXIT)):
                with self.subTest(arm=arm, value=value), tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    source = root / ARTIFACTS[arm]
                    write_policy(arm, source, self.binary, rle_decode.POLICY_FUNCTION, value)
                    caller_dir = root / "caller"
                    caller_dir.mkdir()
                    exe = policy_return(rle_decode, arm, source, self.binary, caller_dir)
                    self.assertEqual(run([exe], caller_dir, 2)[0], code)

    def test_spg_rewritten_policy_and_bypassed_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / ARTIFACTS["mizume"]
            operations = map(json.loads, (ROOT / "examples/rle.jsonl").read_text().splitlines())
            submit(self.binary, source, [op for op in operations if op["op"] not in {"compile", "verify"}])
            graph = json.loads(source.read_bytes())
            first = graph["next_id"]
            # Equivalent body with the original literal replaced by an expression.
            submit(self.binary, source, [
                {"op": "begin", "revision": graph["revision"]},
                {"op": "insert", "node": {"kind": "i32", "value": 250}},
                {"op": "insert", "node": {"kind": "i32", "value": 5}},
                {"op": "replace", "id": 1, "node": {"kind": "binary", "op": "add",
                                                     "left": first, "right": first + 1}},
                {"op": "commit"},
            ])
            for bypass in (False, True):
                if bypass:
                    graph = json.loads(source.read_bytes())
                    call, = (int(k) for k, n in graph["nodes"].items()
                             if n["kind"] == "call" and n["function"] == 3)
                    submit(self.binary, source, [
                        {"op": "begin", "revision": graph["revision"]},
                        {"op": "replace", "id": call, "node": {"kind": "i32", "value": 255}},
                        {"op": "commit"},
                    ])
                before = source.read_bytes()
                grading = root / str(bypass)
                grading.mkdir()
                exe = build("mizume", source, self.binary, grading)
                result = repair_policy_probe(rle_decode, "mizume", source, self.binary, exe, grading)
                self.assertEqual(result["return_exit"], MATCH_EXIT)
                self.assertEqual([r["passed"] for r in result["cases"]], [True, True, True, not bypass])
                self.assertEqual(file_cli.policy_passed(rle_decode, result, MATCH_EXIT), not bypass)
                self.assertEqual(source.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
