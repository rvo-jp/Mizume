"""Verify per-tool traffic across both benchmark transports without agent credentials."""
import json
import unittest

import claude
import file_report
from compare import codex_metrics


class McpTrafficTests(unittest.TestCase):
    def test_equivalent_calls_and_unobserved_replies(self):
        arguments = {"revision": 2, "edits": [{"op": "insert", "node": {"kind": "requirement", "statement": "仕様"}}]}
        body = json.dumps({"diagnostics": [{"code": "unused", "message": "失敗"}]}, ensure_ascii=False)
        contents = [{"type": "text", "text": body}]
        codex_events, claude_events = [], []
        for identifier in ("one", "two"):
            answered = identifier == "one"
            codex_events.append({"type": "item.completed", "item": {
                "type": "mcp_tool_call", "id": identifier, "server": "coctra", "tool": "apply",
                "status": "failed", "arguments": arguments, "result": {"content": contents} if answered else None}})
            claude_events.append({"type": "assistant", "message": {"content": [{
                "type": "tool_use", "id": identifier, "name": "mcp__coctra__apply", "input": arguments}]}})
            if answered:
                claude_events.append({"type": "user", "message": {"content": [{
                    "type": "tool_result", "tool_use_id": identifier, "is_error": True, "content": contents}]}})
        for parser, events in [(codex_metrics, codex_events), (claude.metrics, claude_events)]:
            execution = (1, "\n".join(map(json.dumps, events)), "", 1)
            row = {"success": False, **parser(execution, 350_000)}
            published = file_report.stage_record(row, "coctra", "byte-histogram", "initial", [], 350_000, 2)
            self.assertEqual(published["mcp_tools"], {"apply": 2})
            self.assertEqual(published["mcp_traffic"]["apply"], {
                "argument_bytes": 2 * len(json.dumps(arguments, ensure_ascii=True, separators=(",", ":"))),
                "argument_bytes_observations": 2, "text_bytes": len(body.encode("utf-8")),
                "text_bytes_observations": 1, "edit_counts": [1, 1]})
            self.assertNotIn("仕様", json.dumps(published, ensure_ascii=False))

    def test_historical_trace_keeps_traffic_unobserved(self):
        row = {"success": False, "coctra_trace": [{"tool": "apply", "status": "failed", "diagnostics": []}]}
        self.assertNotIn("mcp_traffic", file_report.stage_record(row, "coctra", "byte-histogram", "initial", [], 350_000))
