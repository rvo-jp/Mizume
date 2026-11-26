"""Call-specific structural changes must be atomic in an interactive draft and through MCP."""
import json
from pathlib import Path
import tempfile
import unittest

from benchmarks.migration.api_migration import ARTIFACTS, GraphEdits, ROOT, run
from benchmarks.recovery.literal_repair_replay import call


class CallArgumentTests(unittest.TestCase):
    binary = ROOT / "target/release/mizume"

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.graph = Path(directory.name) / ARTIFACTS["mizume"]
        self.e = GraphEdits()
        self.edit = {"op":"change_call_argument","caller":"first","callee":"handle","parameter":"flag","from":True,"to":False}

    def make_library(self, first_argument, duplicate_name=False):
        e = self.e
        flag = e.node("parameter", name="flag", ty="bool")
        # Independent of the flag so the test observes the exact edit even when native behavior coincides.
        target = e.function("handle", [flag], e.integer(0))
        param = e.node("parameter", name="flag", ty="bool")
        arg = e.read(param) if first_argument is None else e.node("bool",value=first_argument)
        a = e.node("call", function=target, args=[arg])
        b_arg = e.node("bool", value=True)
        b = e.node("call", function=target, args=[b_arg])
        first = e.function("first", [param], e.binary("add",a,b))
        other_arg = e.node("bool",value=True)
        e.function("first" if duplicate_name else "other", [], e.node("call",function=target,args=[other_arg]))
        e.commit(self.binary, self.graph)
        return first, target, flag, (arg,b_arg), other_arg

    def apply(self, edit):
        return call(self.binary, self.graph, "apply", {"revision":1,"edits":[edit]})

    def test_name_and_id_scopes_and_preservation(self):
        caller, target, param, changed, other = self.make_library(True, True)
        base = json.loads(self.graph.read_bytes())
        for args, code in (({}, "ambiguous_name"), ({"caller":caller,"parameter":"missing"}, "name_not_found"),
                           ({"caller":caller,"parameter":caller},"missing_argument"),
                           ({"caller":caller,"from":1},"policy_type_mismatch"),
                           ({"caller":caller,"to":True},"unchanged_argument"),
                           ({"caller":target},"missing_caller")):
            error, payload = self.apply({**self.edit, **args})
            self.assertTrue(error["isError"])
            self.assertEqual(payload["diagnostics"][0]["code"], code)
            self.assertEqual(json.loads(self.graph.read_bytes()), base)
        result, payload = self.apply({**self.edit,"caller":caller,"callee":target,"parameter":param})
        self.assertFalse(result["isError"])
        self.assertEqual(payload["refactorings"], [{"edit":0,"caller":caller,"callee":target,"parameter":param,"updated_calls":2}])
        for key in changed:
            base["nodes"][str(key)]["value"] = False
        base["revision"] += 1
        self.assertTrue(base["nodes"][str(other)]["value"])
        self.assertEqual(json.loads(self.graph.read_bytes()), base)

    def check_draft_refusal(self, code):
        before = self.graph.read_bytes()
        requests = [{"op":"begin","revision":1},{"op":"insert","node":{"kind":"module","name":"pending","functions":[],"exports":[]}},
                    {"op":"inspect","view":"draft"},self.edit,{"op":"inspect","view":"draft"},{"op":"rollback"}]
        status, out, _, _ = run([self.binary,"session",self.graph], self.graph.parent, 10,
                                 "\n".join(map(json.dumps,requests))+"\n")
        replies = list(map(json.loads,out.splitlines()))
        self.assertEqual(status, 0)
        self.assertEqual(replies[3]["diagnostics"][0]["code"], code)
        self.assertEqual(replies[2]["result"], replies[4]["result"])
        self.assertEqual(self.graph.read_bytes(), before)

    def test_checked_prefix_does_not_leak_into_draft(self):
        self.make_library(False)
        self.check_draft_refusal("call_literal_mismatch")

    def test_computed_argument_is_not_replaced(self):
        self.make_library(None)
        self.check_draft_refusal("call_literal_unknown")

    def test_preserves_existing_forwarding_obligation_on_refusal(self):
        e = self.e
        flag = e.node("parameter",name="flag",ty="bool")
        target = e.function("handle", [flag], e.integer(0))
        wrapper = e.function("first", [], e.node("call",function=target,args=[e.node("bool",value=True)]))
        e.node("module", name="api", functions=[wrapper,target], exports=[wrapper,target])
        e.node("requirement", statement="Preserve compatibility", targets=[wrapper], retained=True,
               delegation={"function":target,"default":True})
        e.commit(self.binary,self.graph)
        self.check_draft_refusal("delegation_mismatch")
