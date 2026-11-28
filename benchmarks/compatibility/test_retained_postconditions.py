"""Enforce independently approved postconditions across verification and publication."""

import ctypes
import json
import os
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from benchmarks.native.native_format import library_name
from benchmarks.support import GraphEdits, call, regression_binary
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.compatibility.qoi.qoi_module_proofs import checkpoint
from benchmarks.compatibility.qoi.qoi_record_proof import checked


@unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"),"requires Z3")
class RetainedPostconditionTests(unittest.TestCase):
    binary = regression_binary()

    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.graph = self.root / "contract.spg.json"
        e = GraphEdits()
        incoming,observed = e.parameters(("input","observed"))
        self.limit = e.integer(10)
        condition = e.binary("and",e.binary("less_than",e.integer(-1),e.read(observed)),
                             e.binary("less_than",e.read(observed),self.limit))
        self.predicate = e.node("function",name="valid_result",params=[incoming,observed],
                                returns="bool",body=e.node("block",statements=[]),result=condition)
        e.node("module",name="spec",functions=[self.predicate],exports=[self.predicate])
        exposed, = e.parameters(["input"])
        self.binding = e.node("let",name="result",ty="i32",value=e.integer(3))
        self.body = e.node("block",statements=[self.binding])
        self.function = e.node("function",name="score",params=[exposed],returns="i32",
                                body=self.body,result=e.read(self.binding))
        self.parameter = exposed
        e.node("module",name="api",functions=[self.function],exports=[self.function])
        self.boundary = e.node("c_export",symbol="score",function=self.function,arity=1)
        self.example = e.node("requirement",statement="Keep the ordinary input",targets=[self.boundary],
                              retained=True,inputs=[0],expected_result=3)
        e.commit(self.binary,self.graph)
        git(self.root,"init","--quiet")
        approved = checkpoint(self.graph,"Approve the output range independently")
        self.condition = dict(kind="requirement",statement="Every result is a decimal digit",
                              retained=True,targets=[self.function],
                              postcondition=dict(commit=approved,predicate=self.predicate))
        self.requirement = e.next_id

    def ok(self, tool, **args):
        return checked(self.binary,self.graph,tool,args)

    def rejected(self, tool, code, **args):
        saved = self.graph.read_bytes()
        envelope,result = call(self.binary,self.graph,tool,args)
        self.assertTrue(envelope["isError"],result)
        [diagnostic] = result["diagnostics"]
        self.assertEqual(diagnostic["code"],code)
        self.assertEqual(self.graph.read_bytes(),saved)
        return diagnostic

    def add_condition(self):
        change = dict(op="insert",node=self.condition)
        result = self.ok("apply",revision=1,verify=True,edits=[change])
        self.assertEqual(result["verified_postconditions"],[self.requirement])
        return checkpoint(self.graph,"Retain the approved output condition")

    def regression(self):
        state = json.loads(self.graph.read_bytes())
        e = GraphEdits(revision=state["revision"],next_id=state["next_id"])
        one_branch = e.binary("equal",e.read(self.parameter),e.integer(2))
        mismatch = e.node("set",binding=self.binding,value=e.integer(10))
        branch = e.node("if",condition=one_branch,then_block=e.node("block",statements=[mismatch]),
                        else_block=e.node("block",statements=[]))
        change = dict(op="replace",id=self.body,node=dict(kind="block",statements=[self.binding,branch]))
        return e.requests[1:]+[change]

    def test_checks_native_results_and_stops_publication_with_a_counterexample(self):
        accepted = self.add_condition()
        regression = self.regression()
        issue = self.rejected("apply","postcondition_failed",revision=2,verify=True,edits=regression)
        self.assertEqual(issue["postcondition"]["inputs"],[2])
        self.assertEqual(issue["postcondition"]["result"],10)
        self.rejected("deliver","postcondition_failed",revision=2,edits=regression,
                      artifact="dylib",output=library_name("refused"),preserve_from=accepted)
        self.assertFalse((self.root/library_name("refused")).exists())
        self.ok("apply",revision=2,edits=regression)
        report = self.ok("verify",summary=True)
        self.assertEqual(report["failed"],0)
        self.assertEqual(report["postconditions_summary"]["violated"],1)
        self.rejected("verify","postcondition_failed",summary=True,strict=True)
        with patch.dict(os.environ,{"MIZUME_Z3":str(self.root/"unavailable")}):
            self.rejected("verify","postcondition_unresolved",summary=True,strict=True)

    def test_requires_an_approved_revision_to_replace_the_condition(self):
        approved = self.add_condition()
        edited_limit = dict(op="replace",id=self.limit,node=dict(kind="i32",value=11))
        self.ok("apply",revision=2,edits=[edited_limit])
        broader = checkpoint(self.graph,"Approve an independent expanded output range")
        revised = dict(self.condition,postcondition=dict(commit=broader,predicate=self.predicate))
        change = [
            dict(op="set_requirement_retained",id=self.requirement,retained=False),
            dict(op="replace",id=self.requirement,node=revised),
        ]
        self.rejected("deliver","postcondition_requirement_changed",revision=3,edits=change,
                      artifact="dylib",output=library_name("unapproved"))
        self.ok("apply",revision=3,edits=change)
        plan = checkpoint(self.graph,"Approve the revised acceptance plan")
        git(self.root,"checkout","--quiet",approved)
        release = self.ok("deliver",revision=2,edits=change+self.regression(),artifact="dylib",
                          output=library_name("approved"),preserve_from=approved,plan_from=plan,
                          revise_requirements=[self.requirement],receipt="summary")
        self.assertEqual(release["artifact"]["status"],"published")
        self.assertEqual(release["verified_postconditions_count"],1)
        library = ctypes.CDLL(str(self.root/library_name("approved")))
        score = library.score
        score.argtypes=[ctypes.c_int32]
        score.restype=ctypes.c_int32
        self.assertEqual((score(0),score(2)),(3,10))
