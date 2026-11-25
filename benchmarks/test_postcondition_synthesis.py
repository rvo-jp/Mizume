"""Select a binding by its approved predicate and preserve unresolved alternatives."""

import json
import os
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from api_migration import GraphEdits, ROOT
from history_recovery_trials import git
from literal_repair_replay import call
from qoi_module_proofs import checkpoint
from qoi_record_proof import checked


@unittest.skipUnless(os.environ.get("COCTRA_Z3") or which("z3"),"requires Z3")
class PostconditionSynthesisTests(unittest.TestCase):
    binary = ROOT/"target/release/coctra"

    def test_selects_without_examples_and_preserves_ambiguous_or_unresolved_choices(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root/"synthesis.spg.json"
            e = GraphEdits()
            input_value, = e.parameters(["value"])
            identity = e.function("identity",[input_value],e.read(input_value))
            parameter, = e.parameters(["value"])
            result = e.node("let",name="result",ty="i32",value=e.read(parameter))
            cond = e.binary("less_than",e.read(parameter),e.integer(0))
            zero = e.node("set",binding=result,value=e.integer(0))
            follow = e.node("if",condition=cond,then_block=e.node("block",statements=[zero]),
                            else_block=e.node("block",statements=[]))
            positive = e.node("function",name="positive",params=[parameter],returns="i32",
                              body=e.node("block",statements=[result,follow]),result=e.read(result))
            library = e.node("module",name="library",functions=[identity,positive],exports=[identity,positive])
            ignored,returned = e.parameters(["input","returned"])
            tested = e.binary("less_than",e.integer(-1),e.read(returned))
            predicate = e.node("function",name="nonnegative",params=[ignored,returned],returns="bool",
                               body=e.node("block",statements=[]),result=tested)
            e.node("module",name="spec",functions=[predicate],exports=[predicate])
            e.commit(self.binary,graph)
            git(root,"init","--quiet")
            approved = checkpoint(graph,"Approve the interval before declaring the API")

            edit = GraphEdits(revision=1,next_id=e.next_id)
            param, = edit.parameters(["value"])
            hole = edit.node("hole",ty="i32")
            target = edit.function("target",[param],hole)
            edit.node("module",name="api",functions=[target],exports=[target])
            requirement = edit.node("requirement",statement="The result is nonnegative",retained=True,
                                    targets=[target],postcondition=dict(commit=approved,predicate=predicate))
            edit.commit(self.binary,graph)
            saved = graph.read_bytes()
            request = dict(revision=2,edits=[dict(op="complete_call",function=target,library=library)])
            with patch.dict(os.environ,{"COCTRA_Z3":str(root/"unavailable")}):
                reply, refused = call(self.binary,graph,"apply",request)
            self.assertTrue(reply["isError"],refused)
            [diagnostic] = refused["diagnostics"]
            self.assertEqual(diagnostic["code"],"synthesis_inconclusive")
            self.assertEqual(diagnostic["postcondition"]["check"]["reason"],"solver_unavailable")
            self.assertEqual(graph.read_bytes(),saved)

            fixed = checked(self.binary,graph,"apply",request)
            info = fixed["completed_call"]
            self.assertEqual((info["callee"],info["postcondition_trials"],info["eliminated_by_postcondition"]),
                             (positive,2,1))
            self.assertEqual(info["native_trials"],0)
            self.assertEqual(fixed["verified_postconditions"],[requirement])

            graph.write_bytes(saved)
            state = json.loads(saved)
            edit = GraphEdits(revision=2,next_id=state["next_id"])
            arg, = edit.parameters(["value"])
            constant = edit.function("zero",[arg],edit.integer(0))
            candidates = [identity,positive,constant]
            patch_library = dict(op="replace",id=library,node=dict(kind="module",name="library",
                                 functions=candidates,exports=candidates))
            checked(self.binary,graph,"apply",dict(revision=2,edits=edit.requests[1:]+[patch_library]))
            before = graph.read_bytes()
            reply,ambiguous = call(self.binary,graph,"apply",dict(request,revision=3))
            self.assertTrue(reply["isError"],ambiguous)
            [diagnostic] = ambiguous["diagnostics"]
            self.assertEqual(diagnostic["code"],"ambiguous_synthesis")
            self.assertEqual(set(diagnostic["call_synthesis"]["passing"]),{positive,constant})
            self.assertEqual(graph.read_bytes(),before)

    def test_selects_a_function_returning_a_record(self):
        with TemporaryDirectory() as directory:
            root=Path(directory).resolve()
            graph=root/"records.spg.json"
            e=GraphEdits()
            field=e.node("record_field",name="value",ty="i32")
            record=e.node("record_type",name="Digit",fields=[field])
            ty=dict(record=record)
            rule_arg=e.node("parameter",name="output",ty=ty)
            field_value=e.node("record_get",value=e.read(rule_arg),field=field)
            check=e.binary("less_than",field_value,e.integer(10))
            predicate=e.node("function",name="below_ten",params=[rule_arg],returns="bool",
                             body=e.node("block",statements=[]),result=check)
            e.node("module",name="spec",functions=[predicate],exports=[predicate])
            variants=[]
            for number in (4,13):
                result=e.node("record_value",record=record,fields=[dict(field=field,value=e.integer(number))])
                variants.append(e.node("function",name=f"value_{number}",params=[],returns=ty,
                                       body=e.node("block",statements=[]),result=result))
            library=e.node("module",name="library",functions=variants,exports=variants)
            e.commit(self.binary,graph)
            git(root,"init","--quiet")
            approved=checkpoint(graph,"Approve the record condition")

            edit=GraphEdits(revision=1,next_id=e.next_id)
            hole=edit.node("hole",ty=ty)
            target=edit.node("function",name="target",params=[],returns=ty,
                             body=edit.node("block",statements=[]),result=hole)
            edit.node("module",name="api",functions=[target],exports=[target])
            obligation=edit.node("requirement",statement="Keep the record value below ten",retained=True,
                                 targets=[target],postcondition=dict(commit=approved,predicate=predicate))
            edit.commit(self.binary,graph)
            result=checked(self.binary,graph,"apply",dict(revision=2,edits=[
                dict(op="complete_call",function=target,library=library)
            ]))
            self.assertEqual(result["completed_call"]["callee"],variants[0])
            self.assertEqual(result["verified_postconditions"],[obligation])
