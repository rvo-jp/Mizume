"""Verify approved properties independently of an implementation's history."""

import os
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.qoi.qoi_module_proofs import checkpoint
from benchmarks.qoi.qoi_record_proof import checked


@unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
class PostconditionTests(unittest.TestCase):
    binary = ROOT / "target/release/mizume"

    def test_approved_predicate_allows_distinct_implementations_and_new_api(self):
        with TemporaryDirectory() as directory:
            graph = Path(directory).resolve() / "new.spg.json"
            e = GraphEdits()
            original,result = e.parameters(("original","result"))
            check = e.binary("and",
                e.binary("less_than",e.integer(-1),e.read(result)),
                e.binary("less_than",e.read(result),e.integer(10)))
            predicate = e.node("function",name="decimal_digit",params=[original,result],returns="bool",
                               body=e.node("block",statements=[]),result=check)
            wrong = e.function("wrong_type",[],e.integer(3))
            rules = [predicate,wrong]
            e.node("module",name="contracts",functions=rules,exports=rules)
            e.commit(self.binary,graph)
            git(graph.parent,"init","--quiet")
            reference = checkpoint(graph,"Approve valid decimal representations before building an API")

            addition = GraphEdits(revision=1,next_id=e.next_id)
            value = addition.integer(3)
            argument, = addition.parameters(["argument"])
            target = addition.function("decimal",[argument],value)
            addition.node("module",name="api",functions=[target],exports=[target])
            checked(self.binary,graph,"apply",dict(revision=1,edits=addition.requests[1:]))
            review = dict(section="postcondition",base_commit=reference,target=target,base_predicate=predicate)
            self.assertEqual(checked(self.binary,graph,"review",review)["postcondition"],dict(status="satisfied"))

            def change(revision, replacement):
                checked(self.binary,graph,"apply",dict(revision=revision,
                    edits=[dict(op="replace",id=value,node=dict(kind="i32",value=replacement))]))

            change(2,7)
            self.assertEqual(checked(self.binary,graph,"review",review)["postcondition"],dict(status="satisfied"))
            change(3,10)
            report = checked(self.binary,graph,"review",review)
            self.assertEqual(report["base_predicate"],predicate)
            self.assertEqual(report["postcondition"]["status"],"violated")
            self.assertEqual(report["postcondition"]["result"],10)
            incompatible = checked(self.binary,graph,"review",dict(review,base_predicate=wrong))
            self.assertEqual(incompatible["postcondition"]["reason"],"postcondition_signature_mismatch")
            reply, refused = call(self.binary,graph,"review",dict(review,base_commit="HEAD"))
            self.assertTrue(reply["isError"],refused)

    def test_an_empty_model_can_witness_a_false_postcondition(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / "empty.spg.json"
            e = GraphEdits()
            record = e.node("record_type",name="Empty",fields=[])
            value = e.node("record_value",record=record,fields=[])
            target = e.node("function",name="make",params=[],returns=dict(record=record),
                            body=e.node("block",statements=[]),result=value)
            result = e.node("parameter",name="result",ty=dict(record=record))
            predicate = e.node("function",name="denied",params=[result],returns="bool",
                               body=e.node("block",statements=[]),result=e.node("bool",value=False))
            e.node("module",name="api",functions=[target,predicate],exports=[target,predicate])
            e.commit(self.binary,graph)
            git(root,"init","--quiet")
            reference = checkpoint(graph,"Record the test condition")
            review = dict(section="postcondition",base_commit=reference,target=target,base_predicate=predicate)
            found = checked(self.binary,graph,"review",review)["postcondition"]
            self.assertEqual(found,dict(status="violated",inputs=[],result=dict(record=record,fields={})))
            with patch.dict(os.environ,{"MIZUME_Z3":str(root/"unavailable")}):
                unresolved = checked(self.binary,graph,"review",review)["postcondition"]
            self.assertEqual(unresolved,dict(status="inconclusive",reason="solver_unavailable"))
