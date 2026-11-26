"""Restore one historical expression without rolling back other graph changes."""
import json
from pathlib import Path
import tempfile
import unittest

from benchmarks.migration.api_migration import GraphEdits, ROOT, run
from benchmarks.recovery.literal_repair_replay import call


class SnapshotRepairTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.graph = Path(temp.name) / "current.spg.json"
        self.reference = self.graph.with_name("passing.spg.json")
        self.binary = ROOT / "target/release/mizume"
        self.e = GraphEdits()

    def save(self, functions, target, expected, substitute=None, inputs=()):
        self.e.node("module", name="api", functions=functions, exports=functions)
        self.req = self.e.node("requirement", retained=True, statement="saved result", targets=[target],
                               inputs=list(inputs), expected_result=expected, **({"substitute":substitute} if substitute else {}))
        self.e.commit(self.binary, self.graph)
        self.reference.write_bytes(self.graph.read_bytes())

    def apply(self, edits):
        revision = json.loads(self.graph.read_bytes())["revision"]
        return call(self.binary, self.graph, "apply", {"revision":revision, "edits":edits})[1]

    def repair(self):
        return self.apply([{"op":"repair_from_snapshot","reference":self.reference.name}])

    def test_substitution_and_unrelated_nodes(self):
        e = self.e
        a, b = e.integer(2), e.integer(9)
        real = e.function("real", [], a)
        mock = e.function("mock", [], b)
        client = e.function("client", [], e.node("call", function=real, args=[]))
        self.save([real, mock, client], client, 9, {"function":real,"replacement":mock})
        self.apply([{"op":"replace","id":i,"node":{"kind":"i32","value":15}} for i in (a,b)])
        snap = json.loads(self.graph.read_bytes())
        answer = self.repair()
        self.assertEqual(answer["snapshot_repair"], {"node":b,"reference_revision":1,"candidates":1,"native_trials":1})
        self.assertEqual(answer["verified_requirements"], [self.req])
        snap["revision"] += 1
        snap["nodes"][str(b)]["value"] = 9
        self.assertEqual(snap, json.loads(self.graph.read_bytes()))
        self.assertEqual(self.repair()["diagnostics"][0]["code"], "no_failing_function_example")

    def test_ambiguity_and_search_limit(self):
        for n in (2, 9):
            with self.subTest(n=n):
                # Give each subcase an independent revision and reference.
                self.graph = self.graph.with_name(f"case-{n}.spg.json")
                self.e = e = GraphEdits()
                terms = [e.node("bool", value=False) for _ in range(n)]
                expr = terms[0]
                for t in terms[1:]:
                    expr = e.binary("and", expr, t)
                param = e.node("parameter", name="unused", ty="bool")
                fn = e.node("function", name="all", params=[param], returns="bool", body=e.node("block",statements=[]),result=expr)
                self.save([fn], fn, False, inputs=[False])
                self.apply([{"op":"replace","id":t,"node":{"kind":"bool","value":True}} for t in terms])
                before = self.graph.read_bytes()
                errors = self.repair()["diagnostics"]
                if n == 2:
                    self.assertTrue(all("distinguishing_example" not in d for d in errors))
                    self.assertEqual([(d["code"],d["node"]) for d in errors],
                                     [("ambiguous_snapshot_repair",t) for t in terms])
                else:
                    self.assertEqual(errors[0]["code"], "repair_search_limit")
                self.assertEqual(before, self.graph.read_bytes())

    def test_no_solution_or_invalid_reference_preserves_interactive_draft(self):
        e = self.e
        a, b, c = [e.integer(value) for value in (1,2,3)]
        fn = e.function("sum", [], e.binary("add",e.binary("add",a,b),c))
        self.save([fn], fn, 6)
        self.apply([{"op":"replace","id":i,"node":{"kind":"i32","value":10}} for i in (a,b,c)])
        committed = self.graph.read_bytes()
        requests = [{"op":"begin","revision":2},{"op":"insert","node":{"kind":"requirement","targets":[fn],"statement":"draft"}},
                    {"op":"inspect","view":"draft"},{"op":"repair_from_snapshot","reference":self.reference.name},
                    {"op":"inspect","view":"draft"},{"op":"rollback"}]
        _, out, _, _ = run([self.binary,"session",self.graph],self.graph.parent,30,
                           "".join(json.dumps(r)+"\n" for r in requests))
        replies = list(map(json.loads,out.splitlines()))
        self.assertEqual(replies[3]["diagnostics"][0]["code"], "no_snapshot_repair")
        self.assertEqual(replies[2],replies[4])
        link = self.graph.with_name("link.spg.json")
        link.symlink_to(self.reference)
        for name, code in ((link.name,"load_failed"),("../passing.spg.json","invalid_repair_reference"),(self.graph.name,"invalid_repair_reference"),
                           ("missing.spg.json","load_failed")):
            result = self.apply([{"op":"repair_from_snapshot","reference":name}])
            self.assertEqual(result["diagnostics"][0]["code"],code)
        self.assertEqual(committed,self.graph.read_bytes())

    def test_restores_operator_and_rechecks_reference(self):
        e = self.e
        a, b = e.integer(7), e.integer(3)
        expr = e.binary("subtract", a, b)
        fn = e.function("diff", [], expr)
        self.save([fn], fn, 4)
        self.apply([{"op":"replace", "id":expr, "node":{"kind":"binary", "op":"add","left":a,"right":b}}])
        broken = self.graph.read_bytes()
        old = self.reference.read_bytes()
        invalid = json.loads(old)
        invalid["nodes"][str(b)]["value"] = 2
        self.reference.write_text(json.dumps(invalid))
        result = self.repair()
        self.assertEqual(result["diagnostics"][0]["code"], "function_example_failed")
        self.assertEqual(broken, self.graph.read_bytes())
        self.reference.write_bytes(old)
        self.assertEqual(self.repair()["snapshot_repair"]["node"], expr)
        self.assertEqual(old, self.reference.read_bytes())

    def test_verified_preview_survives_reference_change_and_rejects_stale_edits(self):
        e = self.e
        expr = e.binary("subtract", e.integer(7), e.integer(3))
        fn = e.function("difference", [], expr)
        self.save([fn], fn, 4)
        op = json.loads(self.reference.read_bytes())["nodes"][str(expr)]
        self.apply([{"op":"replace","id":expr,"node":{**op,"op":"add"}}])
        broken, prior = self.graph.read_bytes(), self.reference.read_bytes()
        result, preview = call(self.binary,self.graph,"verify",{"reference":self.reference.name})
        self.assertFalse(result["isError"])
        self.assertFalse(preview["function_checks"][0]["passed"])
        self.assertEqual(preview["verified_candidate_requirements"], [self.req])
        self.assertEqual(preview["snapshot_repair"]["native_trials"], 1)
        action = preview["suggested_call"]
        self.assertEqual(action, {"tool":"apply","arguments":{"revision":2,"verify":True,
                              "edits":[{"op":"replace","id":expr,"node":op}]}})
        self.assertEqual((self.graph.read_bytes(),self.reference.read_bytes()), (broken,prior))
        self.reference.write_bytes(broken)
        _, invalid = call(self.binary,self.graph,"verify",{"reference":self.reference.name})
        self.assertNotIn("suggested_call",invalid)
        self.assertEqual(invalid["snapshot_diagnostics"][0]["code"],"invalid_repair_reference")
        _, receipt = call(self.binary,self.graph,action["tool"],action["arguments"])
        self.assertEqual(receipt["verified_requirements"],[self.req])
        accepted = self.graph.read_bytes()
        result, reply = call(self.binary,self.graph,action["tool"],action["arguments"])
        self.assertTrue(result["isError"])
        self.assertEqual(reply["diagnostics"][0]["code"],"stale_revision")
        self.reference.write_bytes(prior)
        _, healthy = call(self.binary,self.graph,"verify",{"reference":self.reference.name})
        self.assertTrue(healthy["function_checks"][0]["passed"])
        self.assertNotIn("suggested_call",healthy)
        self.assertEqual(healthy["snapshot_diagnostics"][0]["code"],"no_failing_function_example")
        self.assertEqual(accepted,self.graph.read_bytes())

    def test_requires_unchanged_failing_example(self):
        e = self.e
        value = e.integer(7)
        fn = e.function("seven", [], value)
        self.save([fn], fn, 7)
        self.apply([{"op":"insert", "node":{"kind":"requirement", "statement":"new behavior",
                                            "targets":[fn], "inputs":[], "expected_result":8}}])
        before = self.graph.read_bytes()
        self.assertEqual(self.repair()["diagnostics"][0]["code"], "no_matching_regression_example")
        self.assertEqual(before, self.graph.read_bytes())

    def test_a_pair_of_changes_can_be_the_only_repair(self):
        e = self.e
        values = [e.integer(0),e.integer(0)]
        target = e.function("total",[],e.binary("add",*values))
        self.save([target],target,0)
        self.apply([dict(op="replace",id=id,node=dict(kind="i32",value=i))
                    for i,id in enumerate(values,1)])
        before = json.loads(self.graph.read_bytes())
        result = self.repair()
        self.assertEqual(result["snapshot_repair"],dict(nodes=values,reference_revision=1,
                         candidates=2,native_trials=3,pair_trials=1))
        self.assertEqual(result["verified_requirements"],[self.req])
        before["revision"] += 1
        for id in values:
            before["nodes"][str(id)]["value"] = 0
        self.assertEqual(json.loads(self.graph.read_bytes()),before)

    def test_refuses_all_passing_pairs_when_the_choice_is_ambiguous(self):
        e = self.e
        values = [e.integer(0) for _ in range(3)]
        equations = e.binary("add",e.binary("add",values[0],values[1]),values[2])
        output = e.binary("less_than",equations,e.integer(2))
        target = e.node("function",name="allowed",params=[],returns="bool",
                        body=e.node("block",statements=[]),result=output)
        self.save([target],target,True)
        self.apply([dict(op="replace",id=id,node=dict(kind="i32",value=1)) for id in values])
        before = self.graph.read_bytes()
        diagnostics = self.repair()["diagnostics"]
        self.assertEqual([d["repair_pair"] for d in diagnostics],
                         [[values[0],values[1]],[values[0],values[2]],[values[1],values[2]]])
        self.assertTrue(all(d["code"]=="ambiguous_repair_pair" for d in diagnostics))
        self.assertEqual(self.graph.read_bytes(),before)

    def test_a_pair_cannot_break_a_new_passing_example(self):
        e = self.e
        flag = e.node("parameter",name="single",ty="bool")
        a,b = e.integer(0),e.integer(0)
        left = e.node("let",name="left",ty="i32",value=a)
        right = e.node("let",name="right",ty="i32",value=b)
        result = e.node("let",name="result",ty="i32",value=e.read(left))
        sum_ = e.node("set",binding=result,value=e.binary("add",e.read(left),e.read(right)))
        select = e.node("if",condition=e.read(flag),then_block=e.node("block",statements=[]),
                        else_block=e.node("block",statements=[sum_]))
        target = e.node("function",name="value",params=[flag],returns="i32",
                        body=e.node("block",statements=[left,right,result,select]),result=e.read(result))
        self.save([target],target,0,inputs=(False,))
        self.apply([
            dict(op="replace",id=a,node=dict(kind="i32",value=1)),
            dict(op="replace",id=b,node=dict(kind="i32",value=2)),
            dict(op="insert",node=dict(kind="requirement",retained=True,statement="Keep the newly published value",
                                       targets=[target],inputs=[True],expected_result=1)),
        ])
        before = self.graph.read_bytes()
        self.assertEqual(self.repair()["diagnostics"][0]["code"],"no_snapshot_repair")
        self.assertEqual(self.graph.read_bytes(),before)

    def test_ambiguous_policy_supplies_a_question_for_a_later_session(self):
        e = self.e
        permissions = [e.node("parameter",name=name,ty="bool") for name in ("automatic","manual")]
        flags = [e.node("bool",value=False) for _ in permissions]
        predicates = [e.binary("or", e.read(p), v) for p,v in zip(permissions,flags)]
        check = e.node("function",name="queue",params=permissions,returns="bool",
                       body=e.node("block",statements=[]),result=e.binary("and",*predicates))
        e.node("module",name="policy",functions=[check],exports=[check])
        def requirement(values, expected):
            return {"kind":"requirement","retained":True,"statement":"Queue policy",
                    "targets":[check],"inputs":values,"expected_result":expected}
        for expected in (False, True):
            e.requests.append({"op":"insert","node":requirement([expected,expected],expected)})
        e.commit(self.binary,self.graph)
        self.reference.write_bytes(self.graph.read_bytes())
        self.apply([{"op":"replace","id":i,"node":{"kind":"bool","value":True}} for i in flags])
        broken = self.graph.read_bytes()
        errors = self.repair()["diagnostics"]
        self.assertEqual([(d["code"],d["node"]) for d in errors],
                         [("ambiguous_snapshot_repair",flag) for flag in flags])
        self.assertEqual(self.graph.read_bytes(), broken)
        _, preview = call(self.binary,self.graph,"verify",{"reference":self.reference.name})
        self.assertNotIn("suggested_call",preview)
        self.assertEqual(preview["snapshot_diagnostics"],[{k:v for k,v in d.items() if k!="edit"} for d in errors])
        self.assertEqual(self.graph.read_bytes(),broken)
        probes = [d["distinguishing_example"] for d in errors]
        inputs = probes[0]["inputs"]
        self.assertEqual({p["function"] for p in probes}, {check})
        self.assertEqual(probes[1]["inputs"], inputs)
        self.assertEqual(len(inputs), 2)
        self.assertNotEqual(*inputs)
        self.assertEqual([p["observed"] for p in probes], inputs)
        # Both possible product decisions must select the corresponding restoration.
        for i in range(2):
            self.graph = self.graph.with_name(f"decision-{i}.spg.json")
            self.graph.write_bytes(broken)
            self.apply([{"op":"insert","node":requirement(inputs,probes[i]["observed"])}])
            receipt = self.repair()
            self.assertEqual(receipt["snapshot_repair"]["node"], flags[i])
            self.assertEqual(len(receipt["verified_requirements"]), 3)
            nodes = json.loads(self.graph.read_bytes())["nodes"]
            self.assertEqual([nodes[str(flag)]["value"] for flag in flags], [i != 0,i != 1])
