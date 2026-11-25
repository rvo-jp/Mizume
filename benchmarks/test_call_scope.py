"""Retained direct-call restrictions with independently approved release exceptions."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from api_migration import GraphEdits, ROOT
from history_recovery_trials import git
from literal_repair_replay import call


class CallScopeTests(unittest.TestCase):
    binary = ROOT / "target/release/coctra"

    def test_old_scope_blocks_release_until_an_exception_is_approved(self):
        with TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            graph = project / "library.spg.json"
            e = GraphEdits()
            legacy = e.function("old", [], e.integer(3))
            modern = e.function("modern", [], e.integer(3))
            e.node("module", name="api", functions=[legacy, modern], exports=[legacy, modern])
            shadow = e.function("old", [], e.integer(4))
            e.node("module", name="shadow", functions=[shadow], exports=[shadow])

            def wrapper(name, callee):
                site = e.node("call", function=callee, args=[])
                return e.function(name, [], site), site

            outside, _ = wrapper("outside", legacy)
            e.node("module", name="outside", functions=[outside], exports=[outside])
            first, first_call = wrapper("first", modern)
            fallback, fallback_call = wrapper("fallback", modern)
            same_name, _ = wrapper("same_name", shadow)
            consumers = [first, fallback, same_name]
            selected = e.node("module", name="selected", functions=consumers, exports=consumers)
            boundary = e.node("c_export", function=legacy, symbol="legacy", arity=0)
            e.node("requirement", statement="The legacy binary client sees three", targets=[boundary],
                   expected_result=3, retained=True)
            scope = dict(kind="requirement",statement="Migrate consumers away from the old API",targets=[legacy],
                         forbid_calls=dict(modules=[selected]),retained=True)
            scope_id = e.node(**scope)
            e.commit(self.binary,graph)
            base = graph.read_bytes()
            git(project,"init","--quiet")

            def checkpoint(message):
                git(project,"add",graph.name)
                git(project,"commit","--quiet","-m",message)
                return git(project,"rev-parse","HEAD").decode().strip()

            baseline = checkpoint("approve the initial migration scope")
            reply, verified = call(self.binary,graph,"verify",{})
            self.assertFalse(reply["isError"],verified)
            self.assertIn(scope_id,verified["structural"])
            malformed = (
                dict(scope, forbid_calls=dict(modules=[])),
                dict(scope, forbid_calls=dict(modules=[selected],except_callers=[outside])),
                dict(scope, targets=[boundary]),
            )
            for invalid in malformed:
                reply, refused = call(self.binary,graph,"apply",dict(revision=1,edits=[dict(op="insert",node=invalid)]))
                self.assertTrue(reply["isError"],refused)
                self.assertEqual(refused["diagnostics"][0]["code"],"invalid_call_scope")
                self.assertEqual(graph.read_bytes(),base)
            changed = dict(op="replace",id=fallback_call,node=dict(kind="call",function=legacy,args=[]))
            reply, blocked = call(self.binary,graph,"apply",dict(revision=1,edits=[changed]))
            self.assertTrue(reply["isError"],blocked)
            summary, witness = blocked["diagnostics"]
            self.assertEqual((summary["code"],summary["node"]),("forbidden_call",scope_id))
            self.assertEqual((witness["code"],witness["node"]),("forbidden_call_site",fallback_call))
            self.assertEqual(witness["call_policy"],dict(call=fallback_call,caller=fallback))
            self.assertEqual(graph.read_bytes(),base)

            revised = dict(scope,forbid_calls=dict(modules=[selected],except_callers=[fallback]))
            relax = [dict(op="set_requirement_retained",id=scope_id,retained=False),
                     dict(op="replace",id=scope_id,node=revised)]
            release = dict(revision=1,artifact="dylib",output="updated.dylib",edits=[*relax,changed],
                           preserve_from=baseline)
            reply, refused = call(self.binary,graph,"deliver",release)
            self.assertTrue(reply["isError"],refused)
            self.assertEqual(refused["diagnostics"][0]["code"],"release_preservation_failed")
            self.assertEqual(graph.read_bytes(),base)
            self.assertFalse((project/"updated.dylib").exists())

            reply, approved = call(self.binary,graph,"apply",dict(revision=1,edits=relax))
            self.assertFalse(reply["isError"],approved)
            plan = checkpoint("approve one named compatibility bridge")
            graph.write_bytes(base)
            reply, published = call(self.binary,graph,"deliver",dict(release,plan_from=plan,revise_requirements=[scope_id]))
            self.assertFalse(reply["isError"],published)
            self.assertEqual(published["artifact"]["status"],"published")
            saved = graph.read_bytes()
            self.assertEqual(json.loads(saved)["nodes"][str(scope_id)]["forbid_calls"]["except_callers"],[fallback])

            unauthorized = dict(changed,id=first_call)
            reply, blocked = call(self.binary,graph,"apply",dict(revision=2,edits=[unauthorized]))
            self.assertTrue(reply["isError"],blocked)
            self.assertEqual(blocked["diagnostics"][1]["node"],first_call)
            self.assertEqual(graph.read_bytes(),saved)
