import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

from benchmarks.support import ROOT, regression_binary
from benchmarks.migration.api_migration import write_project
from benchmarks.migration.migration_replay import archive, check_receipts, restore, source_directory
from benchmarks.migration.migration_trials import sources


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
        binary = regression_binary()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            report = root / "report.jsonl"
            directory = source_directory(report)
            directory.mkdir()
            lines = [{"config": {"callers": 2, "unrelated": 0}}]
            for arm in ("mizume", "rust", "cpp"):
                project = root / arm
                project.mkdir()
                write_project(arm, project, binary, 2, 0, "exception")
                lines.append({"arm": arm, "phase":"exception", "repetition":1,
                              "output_sha256": archive(directory, sources(project, arm))})
            report.write_text("".join(json.dumps(line) + "\n" for line in lines))
            output = subprocess.check_output(
                [sys.executable, "-m", "benchmarks.migration.migration_replay", "--binary", binary, report], cwd=ROOT, text=True)
            rows = list(map(json.loads, output.splitlines()))
            self.assertEqual([row["status"] for row in rows[1:]], ["passed"] * 3)
            for row in rows[1:]:
                self.assertEqual(row["checks"], {"ordinary":[True]*5, "substituted":[True]*5})

    def test_public_runner_archives_real_mutation_and_replays_it(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from benchmarks.migration.migration_trials import trial
        from benchmarks.migration.public_migration import make_public

        binary = regression_binary()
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
                return {"mizume_trace":[], "session_sha256":session, "failure":None, "within_token_budget":True}

            with patch("benchmarks.migration.migration_trials.launch", side_effect=perform_edit):
                rows = list(trial(args, "rust", 1, root / "unused-tool", set()))
            self.assertTrue(all(r["passed"] for r in rows))
            migrated, repaired = rows
            self.assertEqual(migrated["output_sha256"], repaired["handoff_sha256"])
            self.assertNotEqual(repaired["input_sha256"], repaired["handoff_sha256"])
            self.assertEqual(repaired["fault_checks"]["legacy"], [False] * 5)
            config = {"scenario":"public", "callers":2, "unrelated":0}
            report.write_text("\n".join(map(json.dumps, [{"config":config}, *rows])) + "\n")
            cmd = [sys.executable, "-m", "benchmarks.migration.migration_replay", "--binary", binary, report]
            verified = list(map(json.loads, subprocess.check_output(cmd, cwd=ROOT, text=True).splitlines()))
            self.assertEqual([r.get("status") for r in verified[1:]], ["passed", "passed"])
            self.assertEqual(verified[-1]["fault_checks"], repaired["fault_checks"])
            repaired["input_sha256"] = migrated["output_sha256"]
            report.write_text("\n".join(map(json.dumps, [{"config":config}, *rows])) + "\n")
            result = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("differs from the specified mutation", result.stderr)

    def test_supplied_examples_follow_the_real_public_migration_and_fault(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from benchmarks.migration.api_migration import ARTIFACTS
        from benchmarks.support import inspect_solution, submit
        from benchmarks.migration.migration_trials import trial
        from benchmarks.migration.public_migration import make_public
        from benchmarks.recovery.recovery_examples import replay_example_start, starting_examples

        binary = regression_binary()
        cases = starting_examples(2, 200)
        wanted = [item[-1] for item in cases]

        def edit(args, arm, project, prompt, **options):
            recovery = "regression" in prompt
            self.assertIn("Preserve the 5 supplied public examples", options["delivery"])
            trace = []
            if arm == "mizume":
                source = project / ARTIFACTS[arm]
                graph, _ = inspect_solution(binary, source)
                revision = graph["revision"]
                operation = ({"op": "repair_literal"} if recovery else
                             {"op": "introduce_variant", "function": {"module":"rates","name":"fee"},
                              "literal":{"value":3}, "name":"delta", "variant":"fee_with_delta","caller_modules":["routes"]})
                submit(binary, source, [{"op":"begin","revision":revision}, operation, {"op":"commit"}])
                trace.append({"tool":"apply", "requested_revision":revision, "committed_revision":revision+1})
            elif recovery:
                file = project / ("legacy.rs" if arm == "rust" else "legacy.cpp")
                file.write_text(file.read_text().replace("-3", "3"))
            else:
                make_public(arm, project, binary, 2, 200, True)
            return {"failure": None, "agent_status":0, "session_sha256":("2" if recovery else "1")*64,
                    "within_token_budget": True, "mizume_trace":trace, "observed_only_mizume_tools":arm=="mizume"}

        with tempfile.TemporaryDirectory() as temp, patch("benchmarks.migration.migration_trials.launch", side_effect=edit):
            args = SimpleNamespace(scenario="public", callers=2, unrelated=200, binary=binary,
                                   sources=Path(temp), rust_analyzer="rust-analyzer", clangd="clangd")
            for arm in ARTIFACTS:
                with self.subTest(arm=arm):
                    migration, recovery = list(trial(args, arm, 1, Path("lsp_query.py"), set(), cases=cases))
                    self.assertTrue(migration["passed"] and recovery["passed"])
                    self.assertGreater(migration["example_bytes_added"], 0)
                    self.assertEqual(migration["output_sha256"], recovery["handoff_sha256"])
                    self.assertEqual(migration["starting_examples"], wanted)
                    for stage in (migration, recovery):
                        _, _, observations = replay_example_start(stage, vars(args), args.sources, binary, cases)
                        self.assertEqual(observations["starting_examples"], stage["starting_examples"])
                        self.assertTrue(stage["examples_preserved"])
                        self.assertEqual(stage["example_results"], wanted)
                    self.assertEqual(recovery["starting_examples"], [-3, 2**31-4, *wanted[2:]])
