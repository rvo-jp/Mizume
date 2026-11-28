import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from benchmarks.migration.api_migration import ARTIFACTS
from benchmarks.support import regression_binary
from benchmarks.agents.compare import record_mizume_result
from benchmarks.migration.migration_replay import digest, restore, sources
from benchmarks.recovery.recovery_examples import ORIGIN, SOURCE_DIR, handoffs, install
from benchmarks.recovery.recovery_trials import (AUDIT_SHA256, CASES, COMPARISON_MODEL, EXPECTED, ORIGIN_SHA256, REPAIR_BINARIES, audited_inputs,
                             check_repair_receipts, conditions, passed, repair_usage, schedule, summarize, trial)


class RecoveryTrialTests(unittest.TestCase):
    def test_native_grader_and_measurement_for_both_conditions(self):
        binary = regression_binary()
        audit_binary, inputs = audited_inputs()
        origin = handoffs(ORIGIN)
        args = SimpleNamespace(binary=binary, rust_analyzer="rust-analyzer", clangd="clangd")
        # Stand in only for agent execution. Restore a known accepted library into the treated workspace.
        def repair(args, arm, project, prompt, *, delivery, observe_commands):
            path = project / ARTIFACTS[arm]
            if arm == "mizume":
                graph = json.loads(path.read_bytes())
                with tempfile.TemporaryDirectory() as temp:
                    restore(SOURCE_DIR, origin[1, arm]["output_sha256"], Path(temp))
                    fixed = json.loads((Path(temp) / ARTIFACTS[arm]).read_bytes())
                graph["nodes"].update(fixed["nodes"])
                graph["revision"] += 1
                path.write_text(json.dumps(graph))
            else:
                restore(SOURCE_DIR, origin[1, arm]["output_sha256"], project)
            return {"failure": None, "agent_status": 0, "session_sha256": "0"*64, "input_tokens": 900,
                    "output_tokens": 80, "seconds": 1, "tool_calls": 2, "within_token_budget": True,
                    "observed_only_mizume_tools": arm == "mizume", "mizume_trace": [{"committed_revision": 9}]}

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            archived, current = work / "archived", work / "current"
            key = (1, "mizume", True)
            restore(SOURCE_DIR, inputs[key], archived)
            restore(SOURCE_DIR, inputs[1, "mizume", False], current)
            install("mizume", current, binary, CASES)
            files = sources(current, "mizume")
            artifact = ARTIFACTS["mizume"]
            self.assertEqual(json.loads(files[artifact]), json.loads((archived / artifact).read_bytes()))
            # Historical reports still require the original byte digest. The live trial uses this build's bytes.
            live_inputs = {**inputs, key: digest(files)}

        with tempfile.TemporaryDirectory() as tmp, patch("benchmarks.recovery.recovery_trials.launch", side_effect=repair):
            directory = Path(tmp)
            if live_inputs[1, "mizume", True] != inputs[1, "mizume", True]:
                with self.assertRaisesRegex(ValueError, "agent input differs"):
                    trial(args, (1, "mizume", True), inputs, Path("lsp_query.py"), directory)
            samples = {}
            for arm in ARTIFACTS:
                for supplied in (False, True):
                    key = (1, arm, supplied)
                    row = trial(args, key, live_inputs, Path("lsp_query.py"), directory)
                    self.assertTrue(row["passed"], row)
                    if supplied:
                        self.assertEqual(row["example_results"], EXPECTED)
                        self.assertFalse(passed({**row, "examples_preserved": False}))
                    samples[arm, supplied] = row

            rows = []
            for rep, arm, supplied in conditions():
                key = (rep, arm, supplied)
                rows.append({**samples[arm, supplied], "input_sha256": inputs[key],
                             "origin_sha256": inputs[rep, arm, False], "repetition": rep,
                             "session_sha256": hashlib.sha256(str(key).encode()).hexdigest()})
            config = {"model": COMPARISON_MODEL, "seed": 0, "token_limit": 350000, "seconds_limit": 180,
                      "origin_sha256": ORIGIN_SHA256, "audit_sha256": AUDIT_SHA256,
                      "environment": {"mizume_sha256": audit_binary}}
            report = directory / "sample.jsonl"
            def write():
                report.write_text("\n".join(map(json.dumps, [{"config": config}, *rows])))
            write()
            summary = summarize(report)
            self.assertEqual(summary["paired_input_change"]["rust"], [0]*5)
            # All four arms receive examples. Two kernels see byte-identical faulty graphs.
            study = directory / "repair.jsonl"
            registered = {**config, "repair_binaries": REPAIR_BINARIES,
                          "example_trials_sha256": hashlib.sha256(report.read_bytes()).hexdigest(),
                          "environment": {"mizume_sha256": REPAIR_BINARIES["after"]}}
            repair_rows = []
            for key, condition in schedule(True):
                rep, arm, supplied = key
                kernel = "before" if condition == "before" else "after"
                repair_rows.append({**samples[arm, supplied], "repetition": rep, "condition": condition,
                                    "binary_sha256": REPAIR_BINARIES[kernel], "input_sha256": inputs[key],
                                    "origin_sha256": inputs[rep, arm, False],
                                    "session_sha256": hashlib.sha256(str((key, condition)).encode()).hexdigest()})
            with patch("benchmarks.recovery.recovery_trials.EXAMPLE_TRIALS", report):
                def write_study():
                    study.write_text("\n".join(map(json.dumps, [{"config": registered}, *repair_rows])))
                write_study()
                measured = summarize(study)
                self.assertEqual(measured["paired_input_change"], {"mizume": [0]*5})
                self.assertEqual(measured["mizume_input_ratio"], {"rust": 1, "cpp": 1})
                self.assertEqual(len(measured["usage"]), 5)
                repair_rows[0]["binary_sha256"] = "0"*64
                write_study()
                with self.assertRaisesRegex(ValueError, "binary"):
                    summarize(study)
            rows[0].update(failure="timeout", agent_status=None, passed=False, input_tokens=None,
                           output_tokens=None, within_token_budget=None)
            write()
            info = summarize(report)["conditions"][rows[0]["arm"]][rows[0]["supplied"]]
            self.assertEqual((info["completed"], info["missing_input_usage"], info["median"]), (4, 1, None))
            grades = directory / "replay.jsonl"
            evidence = [{k: r[k] for k in ("repetition", "arm", "supplied", "input_sha256", "output_sha256",
                                           "checks", "examples_preserved", "example_results") if k in r} for r in rows]
            grades.write_text("\n".join(map(json.dumps, evidence)))
            self.assertEqual(summarize(report), summarize(report, grades))
            rows[1].pop("checks")
            rows[1].update(grading_failure="BuildError", passed=False)
            write()
            self.assertNotEqual(summarize(report), summarize(report, grades))
            grades.write_text("\n".join(map(json.dumps, reversed(evidence))))
            with self.assertRaisesRegex(ValueError, "separate grade"):
                summarize(report, grades)
            rows[-1]["session_sha256"] = rows[0]["session_sha256"]
            write()
            with self.assertRaisesRegex(ValueError, "session"):
                summarize(report)

    def test_count_observable_example_outcomes_only(self):
        step = {"tool": "verify", "status": "completed", "diagnostics": []}
        record_mizume_result(step, {}, {"function_checks": [{"passed": False}, {"passed": True}]}, set(), {})
        self.assertEqual((step["function_check_count"], step["failed_function_checks"]), (2, 1))
        step = {"tool": "verify", "status": "failed", "diagnostics": []}
        record_mizume_result(step, {}, {"diagnostics": []}, set(), {})
        self.assertNotIn("function_check_count", step)

    def test_receipt_needs_the_archived_graph_to_attribute_the_change(self):
        before = {"revision": 2, "nodes": {"8": {"kind": "i32", "value": -3}}}
        final = {"revision": 3, "nodes": {"8": {"kind": "i32", "value": 3}}}
        row = {"mizume_trace": [{"committed_revision": 3, "literal_repair": {
            "literal": 8, "previous": -3, "value": 3}}]}
        observation, = check_repair_receipts(row, before, final)
        self.assertTrue(observation["before_observed"] and observation["after_observed"])
        with self.assertRaisesRegex(ValueError, "unrelated"):
            check_repair_receipts(row, before, {**final, "entry": 9})
        later = {**before, "revision": 4}
        self.assertFalse(check_repair_receipts(row, before, later)[0]["after_observed"])
        trace = [{"tool": "verify"}, {**row["mizume_trace"][0], "tool": "apply", "requested_literal_repair": True},
                 {"tool": "verify"}, {"tool": "nodes"}, {"tool": "apply", "committed_revision": 4}]
        usage = repair_usage({"mizume_trace": trace, "passed": True, "repetition": 1})
        self.assertEqual((usage["attempts"], usage["other_commits"], usage["queries_after_last_repair"]), (1, 1, 2))
