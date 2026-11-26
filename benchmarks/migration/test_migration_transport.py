import json
import shlex
import unittest

from benchmarks.migration.api_migration import COMPARISON_MODEL
from benchmarks.migration.migration_transport import PROJECT, expected_native, observe, order, summarize


def transcript(*items):
    return "\n".join(json.dumps({"type": "item.completed", "item": item}) for item in items)


class TransportEvidenceTests(unittest.TestCase):
    def test_routes_capture_body_and_reject_extra_commands_and_changed_arguments(self):
        arguments = {"revision": 1}
        body = {"revision": 2}
        reply = {"content": [{"type": "text", "text": json.dumps(body)}]}
        mcp = {"type": "mcp_tool_call", "server": "mizume", "tool": "apply", "status": "completed",
               "arguments": arguments, "result": reply}
        raw = shlex.join(["./mizume", "call", PROJECT, "apply", json.dumps(arguments)])
        shell = {"type": "command_execution", "command": shlex.join(["/bin/zsh", "-lc", raw]),
                 "exit_code": 0, "aggregated_output": json.dumps(body)}
        answer = {"type": "agent_message", "text": "OK"}
        for transport, action in (("mcp", mcp), ("shell", shell)):
            self.assertEqual(observe(transcript(action, answer), transport, "apply", arguments), (body, True, 1))
            self.assertEqual(observe(transcript(action, action, answer), transport, "apply", arguments), (None, True, 2))
            self.assertIsNone(observe(transcript(action), transport, "apply", {"revision": True})[0])
        for invalid in ({**mcp, "result": {**reply, "isError": True}}, {**mcp, "result": {"content": [42]}}):
            self.assertIsNone(observe(transcript(invalid), "mcp", "apply", arguments)[0])
        self.assertIsNone(observe(transcript(dict(mcp, server="unrelated")), "mcp", "apply", arguments)[0])
        wrong_command = shell["command"].replace("./mizume", "./unrelated")
        self.assertIsNone(observe(transcript(dict(shell, command=wrong_command)), "shell", "apply", arguments)[0])
        self.assertIsNone(observe(transcript({**shell, "command": raw + " && true"}), "shell", "apply", arguments)[0])

    def test_summary_checks_state_response_native_receipt_and_unique_sessions(self):
        config = {"mode": "agents", "model": COMPARISON_MODEL, "seed": 0, "repetitions": 5,
                  "seconds_limit": 180, "token_limit": 350_000}
        rows = []
        for i, (c, u, rep, transport, tool) in enumerate(order(0, [(200, 200)])):
            edit = tool == "apply"
            final = ("b" if edit else "a") * 64
            rows.append(dict(callers=c, unrelated=u, repetition=rep, transport=transport, tool=tool,
                             input_sha256="a"*64, expected_sha256=final, output_sha256=final,
                             request_sha256="c"*64, response_sha256="d"*64, expected_response_sha256="d"*64,
                             expected_native_checks=expected_native(c,u) if edit else {},
                             updated_calls=c if edit else None, response_bytes=123,
                             session_sha256=f"{i:064x}", agent_status=0, failure=None, answered_ok=True,
                             within_token_budget=True, tool_calls=1, observed_actions=1, seconds=1.3,
                             input_tokens=30000, cached_input_tokens=10000, output_tokens=300))
        self.assertEqual([r["accepted"] for r in summarize(config, rows)], [5]*4)
        for change in ({"response_sha256": None}, {"output_sha256": None}, {"output_tokens": -1}):
            changed = [{**rows[0], **change}, *rows[1:]]
            self.assertEqual(sum(r["accepted"] for r in summarize(config, changed)), 19)
        edit_row = next(r for r in rows if r["tool"] == "apply")
        edit_row["expected_native_checks"] = {}
        with self.assertRaisesRegex(ValueError, "independent checks"):
            summarize(config, rows)
        edit_row["expected_native_checks"] = expected_native(200, 200)
        rows[-1]["session_sha256"] = rows[0]["session_sha256"]
        with self.assertRaisesRegex(ValueError, "reused"):
            summarize(config, rows)
