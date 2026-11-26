import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from benchmarks.migration.migration_scaling import SCALES, summarize_scales
from benchmarks.migration.test_migration_report import fixture


class ScalingTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.binary = self.root / "binary"
        self.binary.write_bytes(b"frozen")
        self.config, self.rows = fixture("comparison")
        keys = ("commit", "system", "release", "architecture", "codex", "rustc", "clang", "clangxx",
                "rust_analyzer", "clangd")
        self.config["environment"] = {**dict.fromkeys(keys, "version"),
                                      "mizume_sha256": hashlib.sha256(b"frozen").hexdigest()}

    def write_report(self, scale, *, failing=False, salt=None):
        path = self.root / f"{scale[0]}-{scale[1]}.jsonl"
        config = {**self.config, "callers": scale[0], "unrelated": scale[1]}
        rows = []
        for original in self.rows:
            row = {**original}
            row["session_sha256"] = hashlib.sha256(f"{salt or scale}-{row['session_sha256']}".encode()).hexdigest()
            row["input_tokens"] += scale[0] + 2 * scale[1]
            if failing and row["arm"] == "rust" and row["repetition"] == 1:
                if row["phase"] == "exception":
                    continue
                row.update(passed=False, failure="agent_failed", agent_status=1)
            rows.append(row)
        path.write_text("\n".join(map(json.dumps, [{"config": config}, *rows])) + "\n")
        return path

    @patch("benchmarks.migration.migration_scaling.check_starters")
    def test_only_change_one_axis_for_complete_cells(self, starters):
        paths = [self.write_report(s, failing=(s == (32, 0))) for s in SCALES]
        report = summarize_scales(paths[::-1], self.binary)
        self.assertEqual(starters.call_count, 6)
        self.assertEqual(report["missing"], [])
        self.assertEqual(len(report["differences"]), 6)
        for diff in report["differences"]:
            a, b = diff["from"], diff["to"]
            self.assertNotIn((32, 0), (a, b))
            self.assertEqual(sum(x != y for x, y in zip(a, b)), 1)
            self.assertEqual(diff["delta_of_medians"]["mizume"]["input_tokens"],
                             2 * (b[0] - a[0]) + 4 * (b[1] - a[1]))
        self.assertEqual(report["cells"][2]["arms"]["rust"]["completed"], 4)

    @patch("benchmarks.migration.migration_scaling.check_starters")
    def test_reject_mixed_conditions_and_sessions(self, _):
        first = self.write_report((2, 0))
        second = self.write_report((32, 0), salt=(2, 0))
        with self.assertRaisesRegex(ValueError, "reused"):
            summarize_scales([first, second], self.binary)
        self.config["environment"]["codex"] = "different"
        self.write_report((32, 0))
        with self.assertRaisesRegex(ValueError, "settings differ"):
            summarize_scales([first, second], self.binary)
        with self.assertRaisesRegex(ValueError, "exactly one"):
            summarize_scales([first, first], self.binary)
        self.binary.write_bytes(b"different")
        with self.assertRaisesRegex(ValueError, "matching binary"):
            summarize_scales([first], self.binary)

    def test_reject_incorrect_initial_scale_even_if_all_grades_pass(self):
        from benchmarks.migration.api_migration import ROOT
        binary = ROOT / "target/release/mizume"
        self.config["environment"]["mizume_sha256"] = hashlib.sha256(binary.read_bytes()).hexdigest()
        with self.assertRaisesRegex(ValueError, "starter differs"):
            summarize_scales([self.write_report((2, 200))], binary)
