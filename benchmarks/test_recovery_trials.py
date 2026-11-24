import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from api_migration import ARTIFACTS, ROOT
from compare import record_coctra_result
from migration_replay import restore
from recovery_examples import ORIGIN, SOURCE_DIR, handoffs
from recovery_trials import (AUDIT_SHA256, COMPARISON_MODEL, EXPECTED, ORIGIN_SHA256, audited_inputs, conditions,
                             passed, summarize, trial)


class RecoveryTrialTests(unittest.TestCase):
    def test_native_grader_and_measurement_for_both_conditions(self):
        binary = ROOT / "target/release/coctra"
        audit_binary, inputs = audited_inputs()
        origin = handoffs(ORIGIN)
        args = SimpleNamespace(binary=binary, rust_analyzer="rust-analyzer", clangd="clangd")
        # Stand in only for agent execution. Restore a known accepted library into the treated workspace.
        def repair(args, arm, project, prompt, *, delivery, observe_commands):
            path = project / ARTIFACTS[arm]
            if arm == "coctra":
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
                    "observed_only_coctra_tools": arm == "coctra", "coctra_trace": [{"committed_revision": 9}]}

        with tempfile.TemporaryDirectory() as tmp, patch("recovery_trials.launch", side_effect=repair):
            directory = Path(tmp)
            samples = {}
            for arm in ARTIFACTS:
                for supplied in (False, True):
                    key = (1, arm, supplied)
                    row = trial(args, key, inputs, Path("lsp_query.py"), directory)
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
                      "environment": {"coctra_sha256": audit_binary}}
            report = directory / "sample.jsonl"
            def write():
                report.write_text("\n".join(map(json.dumps, [{"config": config}, *rows])))
            write()
            summary = summarize(report)
            self.assertEqual(summary["paired_input_change"]["rust"], [0]*5)
            rows[0].update(failure="timeout", agent_status=None, passed=False, input_tokens=None,
                           output_tokens=None, within_token_budget=None)
            write()
            info = summarize(report)["conditions"][rows[0]["arm"]][rows[0]["supplied"]]
            self.assertEqual((info["completed"], info["missing_input_usage"], info["median"]), (4, 1, None))
            rows[-1]["session_sha256"] = rows[0]["session_sha256"]
            write()
            with self.assertRaisesRegex(ValueError, "session"):
                summarize(report)

    def test_count_observable_example_outcomes_only(self):
        step = {"tool": "verify", "status": "completed", "diagnostics": []}
        record_coctra_result(step, {}, {"function_checks": [{"passed": False}, {"passed": True}]}, set(), {})
        self.assertEqual((step["function_check_count"], step["failed_function_checks"]), (2, 1))
        step = {"tool": "verify", "status": "failed", "diagnostics": []}
        record_coctra_result(step, {}, {"diagnostics": []}, set(), {})
        self.assertNotIn("function_check_count", step)
