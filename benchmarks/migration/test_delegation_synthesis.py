"""Persist, resume and verify public wrapper construction through the structural API."""
import ctypes
import json
from pathlib import Path
import tempfile
import unittest

from benchmarks.native.native_format import library_name
from benchmarks.support import GraphEdits, call, regression_binary, submit


class DelegationSynthesisTests(unittest.TestCase):
    binary = regression_binary()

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

    def test_record_projection_constructs_and_protects_legacy_wrappers(self):
        e = GraphEdits()
        count = e.node("record_field", name="written", ty="size")
        consumed = e.node("record_field", name="consumed", ty="size")
        record = e.node("record_type", name="Details", fields=[count, consumed])
        ty = {"record":record}

        def parameters():
            return [e.node("parameter",name="output",ty="byte_output"),
                    e.node("parameter",name="value",ty="i32")]

        output, value = parameters()
        store = e.node("view_write_byte",view=e.read(output),index=e.node("size",value=0),value=e.read(value))
        stored = e.node("let",name="stored",ty="bool",value=store)
        fields = [{"field":count,"value":e.node("size",value=1)},
                  {"field":consumed,"value":e.node("size",value=4)}]
        detailed = e.node("function",name="detailed",params=[output,value],returns=ty,
                          body=e.node("block",statements=[stored]),
                          result=e.node("record_value",record=record,fields=fields))
        detail_arg = e.node("parameter",name="detail",ty=ty)
        projector = e.node("function",name="legacy_result",params=[detail_arg],returns="size",
                           body=e.node("block",statements=[]),
                           result=e.node("record_get",value=e.read(detail_arg),field=count))
        same_type_arg = e.node("parameter",name="detail",ty=ty)
        other = e.node("function",name="other_projection",params=[same_type_arg],returns="size",
                        body=e.node("block",statements=[]),result=e.node("size",value=1))
        wrappers = {}
        for label in ("old", "old_compat"):
            hole = e.node("hole",ty="size")
            params = parameters()
            public = e.node("function",name=label,params=params,returns="size",result=hole,
                            body=e.node("block",statements=[]))
            e.node("c_export",function=public,symbol=label,
                   signature={"params":["mutable_bytes","i32"],"returns":"size"})
            wrappers[public] = (hole, params)
        e.node("module",name="api",functions=[detailed,projector,other,*wrappers],exports=[detailed,*wrappers])
        guard = e.node("requirement",statement="Apply the selected result projection after one call",
                       targets=list(wrappers),retained=True,delegation={"function":detailed,"project":projector})
        for wrapper, byte in zip(wrappers, (65, 66), strict=True):
            e.node("requirement",statement="Write one byte and return one",targets=[wrapper],retained=True,
                   inputs=[{"output":{"initial":[0,7],"expected":[byte,7]}},byte],expected_result={"size":1})
        e.commit(self.binary,self.graph)
        response, checked = call(self.binary,self.graph,"verify",{})
        self.assertTrue(response["isError"], checked)
        self.assertEqual(checked["diagnostics"][0]["code"], "unfilled_hole")
        response, generated = call(self.binary,self.graph,"apply",{ "revision":1,"verify":True,"edits":[
            {"op":"implement_delegation","requirement":guard},
        ]})
        self.assertFalse(response["isError"], generated)
        self.assertEqual(generated["refactorings"],[{"edit":0,"requirement":guard,"implemented_wrappers":2}])
        base = self.graph.with_name("base.spg.json")
        old = self.graph.read_bytes()
        base.write_bytes(old)
        nodes = json.loads(old)["nodes"]
        for wrapper, (hole, params) in wrappers.items():
            self.assertEqual(nodes[str(wrapper)]["result"], hole)
            projection = nodes[str(hole)]
            self.assertEqual(projection["function"], projector)
            call_id, = projection["args"]
            delegated = nodes[str(call_id)]
            self.assertEqual(delegated["function"],detailed)
            self.assertEqual([nodes[str(id)]["binding"] for id in delegated["args"]],params)

        library = self.graph.parent / library_name("compat")
        submit(self.binary,self.graph,[{"op":"compile","artifact":"dylib","output":str(library)}])
        loaded = ctypes.CDLL(str(library))
        for name in ("old", "old_compat"):
            wrapper = getattr(loaded,name)
            wrapper.argtypes = (ctypes.c_void_p,ctypes.c_size_t,ctypes.c_int32)
            wrapper.restype = ctypes.c_size_t
            out = ctypes.create_string_buffer(b"\0\x07",2)
            self.assertEqual(wrapper(out,2,90),1)
            self.assertEqual(out.raw,b"Z\x07")

        any_hole = next(iter(wrappers.values()))[0]
        redirected = {"op":"replace","id":any_hole,"node":{**nodes[str(any_hole)],"function":other}}
        response, refused = call(self.binary,self.graph,"apply",{"revision":2,"edits":[redirected],"verify":True})
        self.assertTrue(response["isError"], refused)
        self.assertEqual(refused["diagnostics"][0]["code"],"delegation_mismatch")
        self.assertEqual(self.graph.read_bytes(),old)

        response, released = call(self.binary,self.graph,"apply",{"revision":2,"verify":True,"edits":[
            {"op":"set_requirement_retained","id":guard,"retained":False},{"op":"remove","id":guard},redirected,
        ]})
        self.assertFalse(response["isError"],released)
        response, review = call(self.binary,self.graph,"review",{"base":base.name,"section":"prior_rules"})
        self.assertFalse(response["isError"],review)
        replayed, = review["items"]
        self.assertEqual((replayed["id"],replayed["status"]),(guard,"failed"))

        response, preservation = call(self.binary,self.graph,"review",{"base":base.name,"section":"preservation"})
        self.assertFalse(response["isError"],preservation)
        summary = preservation["preservation"]
        self.assertEqual(summary["status"],"failed")
        self.assertEqual(summary["c_abi"]["preserved"],2)
        self.assertEqual(summary["old_rules"],{"passed":0,"failed":1,"pending":0,"not_run":0})
        self.assertEqual(summary["old_examples"]["failed"],0)
        self.assertEqual(summary["baseline_comparison"]["passes_in_both"],1)
        self.assertEqual({item["category"] for item in preservation["items"]},
                         {"old_rule","retained_requirement_change"})
