"""Persist, resume and verify public wrapper construction through the structural API."""
import json
from pathlib import Path
import tempfile
import unittest

from api_migration import GraphEdits, ROOT
from literal_repair_replay import call


class DelegationSynthesisTests(unittest.TestCase):
    binary = ROOT/"target/release/coctra"

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.graph = Path(temp.name)/"wrapper.spg.json"

    def test_pending_contract_can_generate_distinct_wrappers_in_a_new_session(self):
        e = GraphEdits()
        n, = e.parameters(("n",))
        default = e.node("parameter",name="default",ty="bool")
        delegate = e.node("function",name="implementation",params=[n,default],returns="bool",
                          body=e.node("block",statements=[]),result=e.read(default))
        stubs = {}
        for name in ("first","second"):
            parameter, = e.parameters(("n",))
            hole = e.node("hole",ty="bool")
            body = e.node("block",statements=[])
            wrapper = e.node("function",name=name,params=[parameter],returns="bool",body=body,result=hole)
            stubs[wrapper] = (parameter,hole)
        functions = [delegate,*stubs]
        e.node("module",name="api",functions=functions,exports=functions)
        contract = dict(kind="requirement",statement="Use the approved default",targets=list(stubs),retained=True,
                        delegation={"function":delegate,"default":True})
        requirement = e.node(**contract)
        e.commit(self.binary,self.graph)
        before = self.graph.read_bytes()

        response,body = call(self.binary,self.graph,"verify",{})
        self.assertFalse(response["isError"],body)
        self.assertNotIn("structural",body)
        self.assertEqual(body["pending_delegations"],[dict(requirement=requirement,wrapper=wrapper,hole=hole)
                                                       for wrapper,(_,hole) in stubs.items()])
        other = dict(contract,delegation={"function":delegate,"default":False})
        response,failure = call(self.binary,self.graph,"apply",dict(revision=1,edits=[dict(op="insert",node=other)]))
        self.assertTrue(response["isError"],failure)
        self.assertEqual(failure["diagnostics"][0]["code"],"conflicting_delegation_requirements")
        self.assertEqual(failure["diagnostics"][0]["delegation"]["prior_requirement"],requirement)
        self.assertEqual(self.graph.read_bytes(),before)

        response,result = call(self.binary,self.graph,"apply",dict(revision=1,verify=True,edits=[
            dict(op="implement_delegation",requirement=requirement),
            *(dict(op="insert",node=dict(kind="requirement",statement="Uses true",targets=[wrapper],
                                         inputs=[value],expected_result=True))
              for wrapper,value in zip(stubs,(-3,19),strict=True)),
        ]))
        self.assertFalse(response["isError"],result)
        self.assertEqual(result["refactorings"],[dict(edit=0,requirement=requirement,implemented_wrappers=2)])
        state = json.loads(self.graph.read_bytes())
        for wrapper,(param,hole) in stubs.items():
            self.assertEqual(state["nodes"][str(wrapper)]["result"],hole)
            node = state["nodes"][str(hole)]
            self.assertEqual(node["function"],delegate)
            observed = [state["nodes"][str(id)] for id in node["args"]]
            self.assertEqual(observed,[dict(kind="read",binding=param),dict(kind="bool",value=True)])
        response,checked = call(self.binary,self.graph,"verify",{})
        self.assertFalse(response["isError"],checked)
        self.assertEqual(checked["structural"],[requirement])
        self.assertNotIn("pending_delegations",checked)
        self.assertTrue(all(row["passed"] for row in checked["function_checks"]))

        completed = self.graph.read_bytes()
        wrapper, (_, hole) = next(iter(stubs.items()))
        response,body = call(self.binary,self.graph,"apply",dict(revision=2,edits=[
            dict(op="replace",id=hole,node=dict(kind="hole",ty="bool")),
            *(dict(op="remove",id=id) for id in state["nodes"][str(hole)]["args"]),
        ]))
        self.assertTrue(response["isError"],body)
        self.assertEqual(body["diagnostics"][0]["code"],"delegation_reopened")
        self.assertEqual(body["diagnostics"][0]["delegation"]["wrapper"],wrapper)
        self.assertEqual(self.graph.read_bytes(),completed)

    def test_pending_stub_refuses_a_default_of_the_wrong_type(self):
        e = GraphEdits()
        p = e.node("parameter",name="default",ty="bool")
        f = e.function("delegate",[p],e.integer(0))
        g = e.function("stub",[],e.node("hole",ty="i32"))
        e.node("module",name="api",functions=[f,g],exports=[f,g])
        e.commit(self.binary,self.graph)
        before = self.graph.read_bytes()
        node = dict(kind="requirement",statement="Use an incompatible default",targets=[g],
                    delegation={"function":f,"default":0})
        response,body = call(self.binary,self.graph,"apply",dict(revision=1,edits=[dict(op="insert",node=node)]))
        self.assertTrue(response["isError"],body)
        self.assertEqual(body["diagnostics"][0]["code"],"delegation_mismatch")
        self.assertEqual(self.graph.read_bytes(),before)
