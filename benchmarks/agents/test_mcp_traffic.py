"""Verify per-tool traffic across both benchmark transports without agent credentials."""
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from benchmarks.agents import claude
from benchmarks.files import file_report
from benchmarks.agents.compare import agent_run, codex_metrics, mizume_call, record_mizume_result


class McpTrafficTests(unittest.TestCase):
    def test_explicit_archive_root_reaches_only_the_mizume_server(self):
        workspace = Path("/scratch/project")
        args = SimpleNamespace(codex="codex", model="model", binary="mizume", seconds=30)
        settings = {"MIZUME_NATIVE_ARCHIVES": "/scratch/project/archives"}
        option = 'mcp_servers.mizume.env.MIZUME_NATIVE_ARCHIVES="/scratch/project/archives"'
        with patch("benchmarks.agents.compare.run") as run:
            agent_run(args, "mizume", workspace, "task", mcp_env=settings)
            self.assertIn(option, run.call_args.args[0])
            agent_run(args, "rust", workspace, "task", mcp_env=settings)
            self.assertNotIn(option, run.call_args.args[0])

    def test_caller_policy_receipt_stays_separate_from_other_refactorings(self):
        args = {"edits":[{"op":"extract_parameter"},{"op":"change_call_argument","caller":"private"}]}
        step = mizume_call("apply", "completed", args)
        change = {"edit":1,"caller":4,"callee":5,"parameter":7,"updated_calls":2}
        record_mizume_result(step, args, {"revision":3,"refactorings":[{"edit":0,"parameter":5,"updated_calls":3},
                            {**change,"name":"private"}, {"edit":2,"legacy_field":8,"variant":11}]}, set(), {})
        self.assertEqual(step["propagated_calls"], 5)
        self.assertEqual(step["requested_call_argument_edits"], [1])
        self.assertEqual(step["call_argument_changes"], [change])
        self.assertNotIn("private", str(step))

    def test_c_header_receipt_commits_without_propagating_calls(self):
        args = {"revision": 3, "edits": [{"op": "export_c_header", "header": "sample.h", "exports": []}]}
        step = mizume_call("apply", "completed", args)
        receipt = {"revision": 4, "refactorings": [{"edit": 0, "declared_exports": [
            {"symbol": "public_function", "id": 12},
        ]}], "changes": {"added": [12], "updated": []}}
        last_commit = {}
        record_mizume_result(step, args, receipt, set(), last_commit)
        self.assertEqual(step["committed_revision"], 4)
        self.assertEqual(last_commit["inserted"], {12})
        self.assertNotIn("propagated_calls", step)

    def test_requested_revision_tracks_only_valid_edit_arguments(self):
        for name in ("apply", "deliver"):
            self.assertEqual(mizume_call(name, "failed", {"revision":0})["requested_revision"], 0)
            for invalid in (-1, True, 2**32, "3"):
                self.assertNotIn("requested_revision", mizume_call(name, "failed", {"revision":invalid}))
        self.assertNotIn("requested_revision", mizume_call("nodes", "completed", {"revision":3}))

    def test_history_recovery_records_the_committed_binding(self):
        step = mizume_call("recover", "completed", {})
        record_mizume_result(step, {}, {"revision": 5, "snapshot_repair": {"node": 87}}, set(), {})
        self.assertEqual(step["committed_revision"], 5)
        self.assertEqual(step["recovered_nodes"], [87])

    def test_equivalent_calls_and_unobserved_replies(self):
        arguments = {"revision": 2, "edits": [{"op": "insert", "node": {"kind": "requirement", "statement": "仕様"}}]}
        body = json.dumps({"diagnostics": [{"code": "unused", "message": "失敗"}]}, ensure_ascii=False)
        contents = [{"type": "text", "text": body}]
        codex_events, claude_events = [], []
        server = "mizume"
        for identifier in ("one", "two"):
            answered = identifier == "one"
            codex_events.append({"type": "item.completed", "item": {
                "type": "mcp_tool_call", "id": identifier, "server": server, "tool": "apply",
                "status": "failed", "arguments": arguments, "result": {"content": contents} if answered else None}})
            claude_events.append({"type": "assistant", "message": {"content": [{
                "type": "tool_use", "id": identifier, "name": f"mcp__{server}__apply", "input": arguments}]}})
            if answered:
                claude_events.append({"type": "user", "message": {"content": [{
                    "type": "tool_result", "tool_use_id": identifier, "is_error": True, "content": contents}]}})
        for parser, events in [(codex_metrics, codex_events), (claude.metrics, claude_events)]:
            execution = (1, "\n".join(map(json.dumps, events)), "", 1)
            row = {"success": False, **parser(execution, 350_000)}
            published = file_report.stage_record(row, "mizume", "byte-histogram", "initial", [], 350_000, 2)
            self.assertEqual(published["mcp_tools"], {"apply": 2})
            self.assertEqual(published["mcp_traffic"]["apply"], {
                "argument_bytes": 2 * len(json.dumps(arguments, ensure_ascii=True, separators=(",", ":"))),
                "argument_bytes_observations": 2, "text_bytes": len(body.encode("utf-8")),
                "text_bytes_observations": 1, "edit_counts": [1, 1]})
            self.assertNotIn("仕様", json.dumps(published, ensure_ascii=False))

    def test_public_variant_records_selection_method_without_display_names(self):
        edits = [{"op": "insert"}, {"op": "introduce_variant", "function": {"module": "pricing", "name": "fee"},
                  "literal": {"value": False}, "caller_modules": ["consumer", 3]},
                 {"op": "introduce_variant", "function": 3, "literal": 4, "caller_modules": [5]}]
        observed = mizume_call("apply", "completed", {"edits": edits})["variant_selectors"]
        self.assertEqual(observed, [
            {"edit": 1, "qualified_function": True, "owner_by_name": True, "literal_by_value": True, "named_caller_modules": 1},
            {"edit": 2, "qualified_function": False, "owner_by_name": False, "literal_by_value": False, "named_caller_modules": 0},
        ])

    def test_historical_trace_keeps_traffic_unobserved(self):
        row = {"success": False, "mizume_trace": [{"tool": "apply", "status": "failed", "diagnostics": []}]}
        self.assertNotIn("mcp_traffic", file_report.stage_record(row, "mizume", "byte-histogram", "initial", [], 350_000))

    def test_observe_repair_attempt_and_integer_receipt_independently(self):
        args = {"revision": 3, "edits": [{"op": "repair_literal"}]}
        receipt = {"function": 2, "literal": 8, "previous": -3, "value": 3, "checked_examples": 2}
        for status, payload, accepted in (
            ("failed", {"diagnostics": [{"code": "ambiguous_literal_repair"}]}, False),
            ("completed", {"revision": 4, "literal_repair": {**receipt, "value": True}}, False),
            ("completed", {"revision": 4, "literal_repair": {**receipt, "message": "private"}}, True),
        ):
            step = mizume_call("apply", status, args)
            record_mizume_result(step, args, payload, set(), {})
            self.assertTrue(step["requested_literal_repair"])
            self.assertEqual(step.get("literal_repair"), receipt if accepted else None)
        step = mizume_call("verify", "completed", {})
        record_mizume_result(step, {}, {"function_checks": [], "literal_repairs": []}, set(), {})
        self.assertEqual(step["literal_repair_suggestions"], 0)
