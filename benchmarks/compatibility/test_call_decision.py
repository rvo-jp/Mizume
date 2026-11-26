"""Return a native-confirmed decision question and accept an explicit answer atomically."""

import json
import os
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.qoi.qoi_record_proof import checked


@unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
class CallDecisionTests(unittest.TestCase):
    binary = ROOT/"target/release/mizume"

    def test_finds_the_single_distinguishing_input_and_applies_the_answer_atomically(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root/"decision.spg.json"
            edits = GraphEdits()
            rare = 1729141789
            x, = edits.parameters(["x"])
            first = edits.function("identity", [x], edits.read(x))
            y, = edits.parameters(["y"])
            result = edits.node("let", name="result", ty="i32", value=edits.read(y))
            match = edits.binary("equal", edits.read(y), edits.integer(rare))
            action = edits.node("set", binding=result, value=edits.integer(0))
            branch = edits.node("if", condition=match, then_block=edits.node("block",statements=[action]),
                                else_block=edits.node("block",statements=[]))
            second = edits.node("function", name="default_for_rare_input", params=[y], returns="i32",
                                body=edits.node("block",statements=[result,branch]), result=edits.read(result))
            library = edits.node("module",name="library",functions=[first,second],exports=[first,second])
            z, = edits.parameters(["z"])
            hole = edits.node("hole",ty="i32")
            target = edits.function("target",[z],hole)
            edits.node("module",name="api",functions=[target],exports=[target])
            edits.node("requirement",statement="Preserve the ordinary zero",targets=[target],
                       inputs=[0],expected_result=0,retained=True)
            edits.commit(self.binary,graph)
            saved = graph.read_bytes()
            select = dict(op="complete_call",function=target,library=library)

            reply, refusal = call(self.binary,graph,"apply",dict(revision=1,edits=[select]))
            self.assertTrue(reply["isError"],refusal)
            [diagnostic] = refusal["diagnostics"]
            self.assertEqual(diagnostic["code"],"ambiguous_synthesis")
            self.assertEqual(diagnostic["call_synthesis"]["computed_example"],dict(
                inputs=[rare],returns=[dict(function=first,actual=rare),dict(function=second,actual=0)]))
            self.assertEqual(graph.read_bytes(),saved)
            with patch.dict(os.environ,{"MIZUME_Z3":str(root/"unavailable")}):
                _, unresolved = call(self.binary,graph,"apply",dict(revision=1,edits=[select]))
            self.assertNotIn("computed_example",unresolved["diagnostics"][0]["call_synthesis"])

            def answer(function, expected):
                return dict(op="insert",node=dict(kind="requirement",statement="Approve the boundary behavior",
                            retained=True,targets=[function],inputs=[rare],expected_result=expected))

            for example, code in ((answer(first,rare),"invalid_edit"),
                                  (answer(target,1),"no_satisfying_call")):
                reply, rejected = call(self.binary,graph,"apply",dict(revision=1,edits=[example,select]))
                self.assertTrue(reply["isError"],rejected)
                self.assertEqual(rejected["diagnostics"][0]["code"],code)
                self.assertEqual(graph.read_bytes(),saved)

            accepted = checked(self.binary,graph,"apply",dict(revision=1,edits=[answer(target,0),select]))
            self.assertEqual(accepted["completed_call"]["callee"],second)
            [new] = accepted["inserted"]
            self.assertEqual(new["edit"],0)
            self.assertIn(new["id"],accepted["verified_requirements"])
            self.assertEqual(accepted["revision"],2)
            graph_nodes = json.loads(graph.read_bytes())["nodes"]
            self.assertEqual(graph_nodes[str(new["id"])]["inputs"],[rare])
            self.assertEqual(graph_nodes[str(hole)]["function"],second)
