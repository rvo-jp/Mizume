import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

from api_migration import ROOT, write_project
from migration_replay import archive, check_receipts, restore, source_directory
from migration_trials import sources


class SourceArchiveTests(unittest.TestCase):
    def test_receipt_revision_and_call_counts_use_exact_snapshots(self):
        base = {"revision": 2, "nodes": {"7": {"kind": "function"},
                "20": {"kind": "call", "function": 7}, "30": {"kind": "call", "function": 7}}}
        submitted = {"revision": 3, "nodes": {**base["nodes"], "7": {"kind": "function", "result": 50},
                     "45": {"kind": "function"}, "50": {"kind": "call", "function": 45},
                     "20": {"kind": "call", "function": 45}}}
        receipt = {"base_revision": 2, "legacy": 7, "variant": 45, "checked_base_nodes": 3,
                   "migrated_calls": 1, "preserved_calls": 1}
        step = {"committed_revision": 3, "verified_migration": receipt}
        self.assertTrue(check_receipts([step], base, submitted)[0]["original_call_counts_checked"])
        changed = {**step, "verified_migration": {**receipt, "migrated_calls": 2, "preserved_calls": 0}}
        with self.assertRaisesRegex(ValueError, "site counts"):
            check_receipts([changed], base, submitted)
        with self.assertRaisesRegex(ValueError, "archived base"):
            check_receipts([{**step, "verified_migration": {**receipt, "checked_base_nodes": 4}}], base, submitted)
        with self.assertRaisesRegex(ValueError, "invalid public"):
            check_receipts([step], base, {**submitted, "revision": 2})
        evidence, = check_receipts([step], base, {"revision": 4, "nodes": {}})
        self.assertTrue(evidence["base_snapshot_matched"])
        self.assertFalse(evidence["committed_snapshot_matched"])
        self.assertFalse(evidence["original_call_counts_checked"])

    def test_integrity_before_restoration(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            project = root / "project"
            project.mkdir()
            files = {"rates/mod.rs": b"some source\n", "solution.rs": b""}
            key = archive(root, files)
            self.assertEqual(archive(root, dict(reversed(list(files.items())))), key)
            restore(root, key, project)
            self.assertEqual(sources(project, "rust"), files)
            for name in ("solution.rs", "../escape"):
                with zipfile.ZipFile(root / (key + ".zip"), "w") as saved:
                    saved.writestr(name, b"changed")
                out = root / "empty"
                out.mkdir(exist_ok=True)
                with self.assertRaises(ValueError):
                    restore(root, key, out)
                self.assertFalse(any(out.iterdir()))
                self.assertFalse((root / "escape").exists())
            (project / "link.rs").symlink_to(root / (key + ".zip"))
            with self.assertRaises(ValueError):
                sources(project, "rust")

    def test_regrades_archived_submissions_of_all_three_arms(self):
        binary = ROOT / "target/release/coctra"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            report = root / "report.jsonl"
            directory = source_directory(report)
            directory.mkdir()
            lines = [{"config": {"callers": 2, "unrelated": 0}}]
            for arm in ("coctra", "rust", "cpp"):
                project = root / arm
                project.mkdir()
                write_project(arm, project, binary, 2, 0, "exception")
                lines.append({"arm": arm, "phase":"exception", "repetition":1,
                              "output_sha256": archive(directory, sources(project, arm))})
            report.write_text("".join(json.dumps(line) + "\n" for line in lines))
            output = subprocess.check_output([sys.executable, ROOT / "benchmarks/migration_replay.py", report], text=True)
            rows = list(map(json.loads, output.splitlines()))
            self.assertEqual([row["status"] for row in rows[1:]], ["passed"] * 3)
            for row in rows[1:]:
                self.assertEqual(row["checks"], {"ordinary":[True]*5, "substituted":[True]*5})

    def test_public_runner_archives_real_mutation_and_replays_it(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from migration_trials import trial
        from public_migration import make_public

        binary = ROOT / "target/release/coctra"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            report = root / "public.jsonl"
            directory = source_directory(report)
            directory.mkdir()
            args = SimpleNamespace(scenario="public", binary=binary, callers=2, unrelated=0, sources=directory,
                                   rust_analyzer="rust-analyzer", clangd="clangd")

            def perform_edit(args, arm, workspace, prompt, **options):
                if "regression" in prompt:
                    legacy = workspace / "legacy.rs"
                    self.assertIn("fee_with_delta(n, -3)", legacy.read_text())
                    legacy.write_text(legacy.read_text().replace("n, -3", "n, 3"))
                    session = "2" * 64
                else:
                    make_public(arm, workspace, binary, 2, 0, True)
                    session = "1" * 64
                return {"coctra_trace":[], "session_sha256":session, "failure":None, "within_token_budget":True}

            with patch("migration_trials.launch", side_effect=perform_edit):
                rows = list(trial(args, "rust", 1, root / "unused-tool", set()))
            self.assertTrue(all(r["passed"] for r in rows))
            migrated, repaired = rows
            self.assertEqual(migrated["output_sha256"], repaired["handoff_sha256"])
            self.assertNotEqual(repaired["input_sha256"], repaired["handoff_sha256"])
            self.assertEqual(repaired["fault_checks"]["legacy"], [False] * 5)
            config = {"scenario":"public", "callers":2, "unrelated":0}
            report.write_text("\n".join(map(json.dumps, [{"config":config}, *rows])) + "\n")
            cmd = [sys.executable, ROOT / "benchmarks/migration_replay.py", report]
            verified = list(map(json.loads, subprocess.check_output(cmd, text=True).splitlines()))
            self.assertEqual([r.get("status") for r in verified[1:]], ["passed", "passed"])
            self.assertEqual(verified[-1]["fault_checks"], repaired["fault_checks"])
            repaired["input_sha256"] = migrated["output_sha256"]
            report.write_text("\n".join(map(json.dumps, [{"config":config}, *rows])) + "\n")
            result = subprocess.run(cmd, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("differs from the specified mutation", result.stderr)
