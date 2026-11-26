"""Verify that a failed MCP batch can be repaired without weakening its checks."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.recovery.draft_recovery import exchange


class DraftRecoveryTests(unittest.TestCase):
    binary = ROOT / "target/release/mizume"

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.project = Path(directory.name)
        self.graph = self.project / "program.spg.json"
        e = GraphEdits()
        parameter, = e.parameters(("value",))
        self.identity = e.function("identity", [parameter], e.read(parameter))
        self.literal = e.integer(3)
        self.call = e.node("call", function=self.identity, args=[self.literal])
        self.entry = e.function("answer", [], self.call)
        e.node("module", name="api", functions=[self.identity,self.entry], exports=[self.identity,self.entry])
        self.example = e.node("requirement", statement="The answer is 3", targets=[self.entry],
                              expected_result=3, retained=True)
        e.commit(self.binary, self.graph)
        self.next_id = e.next_id
        self.before = self.graph.read_bytes()

    def series(self, *calls):
        _, _, responses = exchange(self.binary, self.graph, calls)
        return responses

    def arguments(self, mode, edits=(), **fields):
        return dict(revision=1, draft=mode, edits=list(edits), **fields)

    def edit_literal(self, value):
        return dict(op="replace", id=self.literal, node=dict(kind="i32",value=value))

    def test_resume_cannot_omit_the_initial_native_verification(self):
        responses = self.series(
            ("apply", self.arguments("keep", [self.edit_literal(7)], verify=True)),
            ("nodes", dict(ids=[self.literal])),
            ("nodes", dict(ids=[self.literal], draft=True)),
            ("apply", self.arguments("resume")),
            ("apply", self.arguments("resume", [self.edit_literal(3)])),
            ("apply", self.arguments("resume") | dict(revision=2)),
        )
        first = responses[0]["diagnostics"][0]
        self.assertEqual(first["code"], "function_example_failed")
        self.assertEqual(first["draft"], dict(revision=1, next_id=self.next_id, applied_edits=1))
        self.assertEqual(responses[1]["nodes"][0]["node"]["value"], 3)
        self.assertEqual(responses[2]["nodes"][0]["node"]["value"], 7)
        self.assertTrue(responses[2]["draft"])
        repeated = responses[3]["diagnostics"][0]
        self.assertEqual(repeated["code"], "function_example_failed")
        self.assertEqual(repeated["draft"]["applied_edits"], 0)
        self.assertEqual(responses[4]["revision"], 2)
        self.assertEqual(responses[4]["verified_requirements"], [self.example])
        self.assertEqual(responses[5]["diagnostics"][0]["code"], "no_held_draft")

    def test_resume_also_retains_a_call_policy_and_checks_revision(self):
        policy = dict(function=self.identity, argument=0, value=3)
        responses = self.series(
            ("apply", self.arguments("keep", [self.edit_literal(7)], call_policy=policy)),
            ("apply", self.arguments("resume") | dict(revision=0)),
            ("apply", self.arguments("resume", call_policy=dict(policy, value=7))),
            ("apply", self.arguments("resume")),
            ("apply", self.arguments("resume", [self.edit_literal(3)])),
        )
        first = responses[0]["diagnostics"][0]["code"]
        self.assertEqual(first, "call_policy_failed")
        self.assertEqual(responses[1]["diagnostics"][0]["code"], "stale_revision")
        self.assertEqual(responses[2]["diagnostics"][0]["code"], "invalid_arguments")
        self.assertEqual(responses[3]["diagnostics"][0]["code"], first)
        self.assertEqual(responses[4]["checked_calls"], 1)

    def test_resume_retains_the_prefix_and_does_not_execute_later_edits(self):
        good = dict(op="insert",node=dict(kind="i32",value=3))
        invalid = dict(op="remove",id=4_000_000)
        skipped = self.edit_literal(9)
        redirected = dict(op="replace",id=self.call,
                          node=dict(kind="call",function=self.identity,args=[self.next_id]))
        responses = self.series(
            ("apply", self.arguments("keep", [good,invalid,skipped], verify=True)),
            ("nodes", dict(ids=[self.literal,self.next_id], draft=True)),
            ("apply", self.arguments("resume", [redirected,dict(op="remove",id=self.literal)])),
        )
        diag = responses[0]["diagnostics"][0]
        self.assertEqual(diag["code"], "missing_node")
        self.assertEqual(diag["edit"], 1)
        self.assertEqual(diag["draft"], dict(revision=1,next_id=self.next_id+1,applied_edits=1))
        self.assertEqual([row["node"]["value"] for row in responses[1]["nodes"]], [3,3])
        self.assertEqual(responses[2]["verified_requirements"], [self.example])
        state = json.loads(self.graph.read_bytes())
        self.assertNotIn(str(self.literal), state["nodes"])
        self.assertEqual(state["nodes"][str(self.call)]["args"], [self.next_id])

    def test_discard_and_disconnect_leave_the_committed_program_unchanged(self):
        bad = ("apply", self.arguments("keep", [self.edit_literal(7)], verify=True))
        responses = self.series(
            bad,
            ("apply", dict(revision=1, edits=[self.edit_literal(3)])),
            ("apply", self.arguments("discard")),
            ("apply", self.arguments("resume")),
            bad,
        )
        self.assertEqual(responses[1]["diagnostics"][0]["code"], "transaction_active")
        self.assertEqual(responses[2], dict(revision=1,discarded=True))
        self.assertEqual(responses[3]["diagnostics"][0]["code"], "no_held_draft")
        self.assertEqual(self.graph.read_bytes(), self.before)
        response, = self.series(("apply", self.arguments("resume")),)
        self.assertEqual(response["diagnostics"][0]["code"], "no_held_draft")
        shell = subprocess.run([self.binary, "call", self.graph, "apply",
                                json.dumps(self.arguments("keep",[self.edit_literal(7)]))],
                               cwd=self.project,capture_output=True,timeout=15)
        self.assertNotEqual(shell.returncode, 0)
        self.assertEqual(json.loads(shell.stdout)["diagnostics"][0]["code"], "mcp_session_required")
