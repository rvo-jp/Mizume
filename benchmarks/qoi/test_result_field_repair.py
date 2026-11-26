"""Restore a unique recorded field binding and reject ambiguous or insufficient restores."""

import json
import os
from pathlib import Path
from shutil import which
from subprocess import run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.qoi.qoi_module_proofs import checkpoint
from benchmarks.qoi.qoi_record_proof import checked


@unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
class ResultFieldRepairTests(unittest.TestCase):
    binary = ROOT / "target/release/mizume"

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        self.graph = root / "result.spg.json"
        edits = GraphEdits()
        a, b = edits.parameters(("first", "second"))
        take = edits.function("take", [a,b], edits.read(a))
        edits.node("module", name="core", functions=[take], exports=[take])
        a, b = edits.parameters(("a", "b"))
        self.calls = [edits.node("call", function=take, args=[edits.read(a),edits.read(b)]) for _ in range(2)]
        self.result = edits.binary("add", *self.calls)
        client = edits.function("client", [a,b], self.result)
        a, b = edits.parameters(("a", "b"))
        forwarded = edits.node("call",function=client,args=[edits.read(a),edits.read(b)])
        observer = edits.function("observer",[a,b],forwarded)
        public = [client,observer]
        clients = edits.node("module", name="clients", functions=public, exports=public)
        edits.node("requirement", statement="Keep the normal client example", targets=[client],
                   inputs=[0,0], expected_result=0, retained=True)
        fields = [edits.node("record_field", name=name, ty="i32") for name in ("second","first")]
        record = edits.node("record_type", name="Pair", fields=fields)
        edits.commit(self.binary,self.graph)
        git(root,"init","--quiet")
        previous = checkpoint(self.graph,"Approve the scalar result")
        rule = dict(kind="requirement", statement="Preserve all client return values", targets=[clients],
                    preserve_result_from=previous, retained=True)
        reply = self.ok("apply",revision=1,verify=True,edits=[dict(op="insert",node=rule)])
        [self.requirement] = reply["verified_result_equivalence"]
        pack = dict(op="pack_parameters",function=take,variant="take_pair",name="pair",
                    caller_modules=[clients],pack=dict(start=0,record=record))
        self.ok("apply",revision=2,verify=True,edits=[pack])
        run([self.binary,"track-ids",self.graph],check=True,capture_output=True,text=True)
        self.reference = checkpoint(self.graph,"Approve the typed calls")
        self.clean = self.state()
        self.restore = dict(op="restore_result_fields",requirement=self.requirement,reference_commit=self.reference)

    def state(self):
        return json.loads(self.graph.read_bytes())

    def ok(self, tool, **arguments):
        return checked(self.binary,self.graph,tool,arguments)

    def swap(self, index):
        nodes = self.clean["nodes"]
        [record] = nodes[str(self.calls[index])]["args"]
        original = nodes[str(record)]
        fields = original["fields"]
        reversed_values = [item["value"] for item in reversed(fields)]
        return dict(op="replace",id=record,node=dict(original,fields=[
            dict(item,value=value) for item,value in zip(fields,reversed_values)
        ]))

    def stage(self, *changes):
        return self.ok("apply",revision=self.clean["revision"],edits=list(changes))["revision"]

    def test_restores_one_binding_and_preserves_a_change_to_the_same_function(self):
        swap = self.swap(0)
        node = self.clean["nodes"][str(self.result)]
        reordered = dict(node, left=node["right"], right=node["left"])
        revision = self.stage(swap, dict(op="replace",id=self.result,node=reordered))
        before = self.ok("verify",summary=True)
        self.assertEqual(before["failed"],0)
        self.assertEqual(before["result_equivalence_summary"]["different"],2)
        result = self.ok("apply",revision=revision,edits=[self.restore])
        self.assertEqual(result["verified_result_equivalence"],[self.requirement])
        self.assertEqual(len(result["verified_requirements"]),1)
        self.assertEqual(result["result_field_repair"]["repaired_records"],1)
        self.assertEqual(result["result_field_repair"]["repaired_functions"],2)
        nodes = self.state()["nodes"]
        self.assertEqual(nodes[str(self.result)],reordered)
        original = self.clean["nodes"][str(swap["id"])]
        repaired = nodes[str(swap["id"])]
        self.assertCountEqual(original["fields"],repaired["fields"])
        self.assertEqual([field["value"] for field in repaired["fields"]],
                         [field["value"] for field in swap["node"]["fields"]])

    def assert_refused(self, revision, operation, code):
        original = self.graph.read_bytes()
        reply, refused = call(self.binary,self.graph,"apply",dict(revision=revision,edits=[operation]))
        self.assertTrue(reply["isError"],refused)
        [diagnostic] = refused["diagnostics"]
        self.assertEqual(diagnostic["code"],code)
        self.assertEqual(self.graph.read_bytes(),original)
        return diagnostic

    def test_requires_an_exact_reference_and_rejects_two_local_candidates(self):
        swaps = [self.swap(0),self.swap(1)]
        revision = self.stage(*swaps)
        self.assert_refused(revision,dict(self.restore,reference_commit="HEAD"),"invalid_result_repair_reference")
        diagnostic = self.assert_refused(revision,self.restore,"no_unique_result_repair")
        self.assertCountEqual(diagnostic["result_equivalence"]["candidate_records"],[swap["id"] for swap in swaps])

    def test_refuses_if_the_result_proof_still_fails(self):
        node = self.clean["nodes"][str(self.result)]
        revision = self.stage(self.swap(0),dict(op="replace",id=self.result,node=dict(node,op="subtract")))
        self.assert_refused(revision,self.restore,"result_equivalence_failed")
