"""Exercise the Git-scoped proof API, including native confirmation of witnesses."""

import os
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from api_migration import GraphEdits, ROOT
from history_recovery_trials import git
from literal_repair_replay import call


class ScalarEquivalenceTests(unittest.TestCase):
    binary = ROOT / "target/release/coctra"

    def commit(self, graph, e):
        e.commit(self.binary, graph)
        root = graph.parent
        git(root, "init", "--quiet")
        git(root, "add", graph.name)
        git(root, "commit", "--quiet", "-m", "Approve the scalar baseline")
        return git(root, "rev-parse", "HEAD").decode().strip()

    def test_pinned_commit_and_analysis_bounds_work_without_a_solver(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / "program.spg.json"
            e = GraphEdits()
            value = e.integer(5)
            entry_body = e.node("block",statements=[])
            function = e.node("function",name="public",params=[],returns="i32",body=entry_body,result=value)
            e.node("module", name="external", functions=[function], exports=[function])
            base = self.commit(graph, e)
            arguments = dict(section="equivalence", target=function, revision=1)
            with patch.dict(os.environ, {"COCTRA_Z3":str(root / "uninstalled-z3")}):
                reply, refused = call(self.binary,graph,"review",dict(arguments,base_commit="HEAD"))
                self.assertTrue(reply["isError"],refused)
                self.assertEqual(refused["diagnostics"][0]["code"],"invalid_arguments")
                reply, result = call(self.binary,graph,"review",dict(arguments,base_commit=base))
                self.assertFalse(reply["isError"],result)
                self.assertEqual(result["equivalence"],dict(status="inconclusive",reason="solver_unavailable"))
                reply, refused = call(self.binary,graph,"review",dict(arguments,base_commit=base,target=value))
                self.assertTrue(reply["isError"],refused)
                self.assertEqual(refused["diagnostics"][0]["code"],"invalid_equivalence_target")

            loop, body, condition = e.next_id+2, e.next_id+1, e.next_id
            edits = [
                dict(op="insert",node=dict(kind="bool",value=False)),
                dict(op="insert",node=dict(kind="block",statements=[])),
                dict(op="insert",node=dict(kind="while",condition=condition,body=body)),
                dict(op="replace",id=entry_body,node=dict(kind="block",statements=[loop])),
            ]
            reply, applied = call(self.binary,graph,"apply",dict(revision=1,edits=edits))
            self.assertFalse(reply["isError"],applied)
            reply, result = call(self.binary,graph,"review",dict(arguments,base_commit=base,revision=2))
            self.assertFalse(reply["isError"],result)
            self.assertEqual(result["equivalence"],dict(status="unsupported",side="candidate",node=loop,
                                                        reason="unsupported_statement"))

    @unittest.skipUnless(os.environ.get("COCTRA_Z3") or which("z3"), "requires Z3")
    def test_counterexample_matches_shift_width_sign_and_native_branches(self):
        with TemporaryDirectory() as directory:
            graph = Path(directory).resolve() / "program.spg.json"
            e = GraphEdits()
            word, shift = e.parameters(("word","shift"))
            wide = e.node("parameter",name="wide",ty="size")
            enabled = e.node("parameter",name="enabled",ty="bool")
            advanced = e.binary("size_add",e.read(wide),e.node("size",value="18446744073709551615"))
            truncated = e.node("size_low_i32",value=advanced)
            selection = e.node("let",name="result",ty="i32",value=truncated)
            left,right = e.read(word),e.read(shift)
            operation = e.binary("rotate_left",left,right)
            change = e.node("set",binding=selection,value=operation)
            signed_negative = e.binary("less_than",e.read(word),e.integer(0))
            condition = e.binary("and",e.read(enabled),signed_negative)
            branch = e.node("if",condition=condition,then_block=e.node("block",statements=[change]),
                            else_block=e.node("block",statements=[]))
            function = e.node("function",name="step",params=[word,shift,wide,enabled],returns="i32",
                              body=e.node("block",statements=[selection,branch]),result=e.read(selection))
            e.node("module",name="scalar",functions=[function],exports=[function])
            base = self.commit(graph,e)

            arguments = dict(base_commit=base,section="equivalence",target=function)
            reply, result = call(self.binary,graph,"review",arguments)
            self.assertFalse(reply["isError"],result)
            self.assertEqual(result["equivalence"],dict(status="equivalent"))
            replace = dict(op="replace",id=operation,node=dict(kind="binary",op="logical_shift_right",
                                                                left=left,right=right))
            reply, applied = call(self.binary,graph,"apply",dict(revision=1,edits=[replace]))
            self.assertFalse(reply["isError"],applied)
            reply, result = call(self.binary,graph,"review",dict(arguments,revision=2))
            self.assertFalse(reply["isError"],result)
            witness = result["equivalence"]
            self.assertEqual(witness["status"],"different",witness)
            word_value, shift_value, wide_value, enabled_value = witness["inputs"]
            self.assertTrue(enabled_value)
            self.assertLess(word_value,0)
            self.assertEqual(set(wide_value),{"size"})
            bits = word_value & 0xffffffff
            shift_mod = shift_value & 31
            rotated = ((bits << shift_mod) | (bits >> (32-shift_mod))) & 0xffffffff
            self.assertEqual(witness["baseline_result"] & 0xffffffff,rotated)
            self.assertEqual(witness["candidate_result"] & 0xffffffff,bits >> shift_mod)
