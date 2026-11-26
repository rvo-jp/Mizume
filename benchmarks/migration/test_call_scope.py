"""Retained direct-call restrictions with independently approved release exceptions."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.recovery.draft_recovery import exchange
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.recovery.literal_repair_replay import call


class CallScopeTests(unittest.TestCase):
    binary = ROOT / "target/release/mizume"

    def test_repair_uses_committed_forwarding_and_keeps_approved_exceptions(self):
        with TemporaryDirectory() as directory:
            graph = Path(directory).resolve() / "repair.spg.json"
            e = GraphEdits()
            value, amount = e.parameters(("value", "amount"))
            modern = e.function("modern", [value,amount], e.binary("add",e.read(value),e.read(amount)))
            original, = e.parameters(("value",))
            forwarded = e.node("call",function=modern,args=[e.read(original),e.integer(3)])
            legacy = e.function("old",[original],forwarded)
            e.node("module",name="services",functions=[modern,legacy],exports=[modern,legacy])
            policy = e.node("requirement",statement="Old service supplies three",targets=[legacy],retained=True,
                            delegation=dict(function=modern,default=3))

            def consumer(name, adapted):
                parameter, = e.parameters(("input",))
                first = e.read(parameter)
                extra = e.integer(3) if adapted else None
                args = [first,extra] if adapted else [first]
                callsite = e.node("call",function=modern if adapted else legacy,args=args)
                function = e.function(name,[parameter],callsite)
                e.node("requirement",statement="Keep the result and argument",targets=[function],retained=True,
                       inputs=[5],expected_result=8)
                return function,callsite,first,extra

            first = consumer("first",True)
            second = consumer("second",True)
            fallback = consumer("fallback",False)
            owners = [entry[0] for entry in (first,second,fallback)]
            selected = e.node("module",name="migrated",functions=owners,exports=owners)
            scope = e.node("requirement",statement="Use the modern service",targets=[legacy],retained=True,
                           forbid_calls=dict(modules=[selected],except_callers=[fallback[0]]))
            e.commit(self.binary,graph)
            snapshot = graph.read_bytes()
            old_nodes = json.loads(snapshot)["nodes"]
            stale = []
            for _,site,first_arg,extra in (first,second):
                stale.extend([dict(op="replace",id=site,node=dict(kind="call",function=legacy,args=[first_arg])),
                              dict(op="remove",id=extra)])
            repair = dict(op="enforce_call_scope",requirement=scope)
            args = [dict(revision=1,draft="keep",edits=stale,verify=True),
                    dict(revision=1,draft="resume",edits=[repair])]
            _, events, reports = exchange(self.binary,graph,[("apply",item) for item in args])
            self.assertTrue(events[0]["result"]["isError"],reports[0])
            self.assertEqual(reports[0]["diagnostics"][0]["code"],"forbidden_call")
            self.assertFalse(events[1]["result"]["isError"],reports[1])
            proof, = reports[1]["refactorings"]
            self.assertEqual(proof,dict(edit=0,requirement=scope,updated_calls=2,forwarding_requirements=[policy]))
            self.assertEqual(len(reports[1]["verified_requirements"]),3)
            state = json.loads(graph.read_bytes())["nodes"]
            for _,site,first_arg,_ in (first,second):
                self.assertEqual(state[str(site)]["function"],modern)
                first_position, generated = state[str(site)]["args"]
                self.assertEqual(first_position,first_arg)
                self.assertEqual(state[str(generated)],dict(kind="i32",value=3))
            self.assertEqual(state[str(fallback[1])],old_nodes[str(fallback[1])])

            other = graph.with_name("no-approval.spg.json")
            other.write_bytes(snapshot)
            revoke = [dict(op="set_requirement_retained",id=policy,retained=False),dict(op="remove",id=policy)]
            reply, accepted = call(self.binary,other,"apply",dict(revision=1,edits=revoke))
            self.assertFalse(reply["isError"],accepted)
            before = other.read_bytes()
            reply, failed = call(self.binary,other,"apply",dict(revision=2,edits=[*stale,repair]))
            self.assertTrue(reply["isError"],failed)
            self.assertEqual(failed["diagnostics"][0]["code"],"no_equivalent_scope_repair")
            self.assertEqual(other.read_bytes(),before)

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
            self.assertEqual(refused["diagnostics"][0]["code"],"release_preservation_failed",refused)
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
