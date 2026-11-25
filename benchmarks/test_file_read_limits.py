"""Verify bounded file capabilities through parameter forwarding and path returns."""
import json
from pathlib import Path
import tempfile
import unittest

from api_migration import GraphEdits, ROOT
from draft_recovery import exchange
from literal_repair_replay import call


class FileReadLimitTests(unittest.TestCase):
    binary = ROOT / "target/release/coctra"

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.graph = Path(directory.name)/"bounded.spg.json"
        e = GraphEdits()
        low = e.node("parameter",name="low",ty="path")
        high = e.node("parameter",name="high",ty="path")
        choose_low = e.node("parameter",name="use_low",ty="bool")
        path = e.node("let",name="chosen",ty="path",value=e.read(high))
        use_low = e.node("set",binding=path,value=e.read(low))
        switch = e.node("if",condition=e.read(choose_low),then_block=e.node("block",statements=[use_low]),
                        else_block=e.node("block",statements=[]))
        select = e.node("function",name="select",params=[low,high,choose_low],returns="path",
                        body=e.node("block",statements=[path,switch]),result=e.read(path))
        input_ = e.node("parameter",name="file",ty="path")
        contents = e.node("byte_buffer",name="contents",source=e.read(input_))
        read = e.node("function",name="length",params=[input_],returns="i32",
                      body=e.node("block",statements=[contents]),result=e.node("byte_len",buffer=contents))
        self.a = e.node("parameter",name="first",ty="path")
        b = e.node("parameter",name="second",ty="path")
        self.pick = e.node("parameter",name="pick_first",ty="bool")
        derived = e.node("call",function=select,args=[e.read(self.a),e.read(b),e.read(self.pick)])
        self.length = e.node("call",function=read,args=[derived])
        self.entry = e.function("main", [self.a,b,self.pick], self.length)
        self.other = read
        e.requests.append(dict(op="set_entry",entry=self.entry))
        e.commit(self.binary,self.graph)
        self.first_id = e.next_id

    def apply(self, *nodes, verify=False):
        return call(self.binary,self.graph,"apply",dict(
            revision=1,verify=verify,edits=[dict(op="insert",node=node) for node in nodes]))

    def policy(self, *limits, target=None):
        return dict(kind="requirement",statement="Limit file size along this argument",retained=True,
                    targets=[target or self.entry],file_read_limits=list(limits))

    def native(self, first, pick, expected, alias=False, second="XYZ"):
        setup = {"b":second}
        if first is not None:
            setup["a"] = first
        return dict(kind="requirement",statement="Observe the selected limit",retained=True,
                    targets=[self.entry],exit_code=expected,inputs=["a","a" if alias else "b",pick],
                    files={"setup":setup,"expect":{"a":first,"b":second}})

    def test_path_budget_survives_a_mutable_binding_and_a_return(self):
        broad = self.policy(dict(parameter=self.a,max_bytes=2))
        strict = self.policy(dict(parameter=self.a,max_bytes=1)) | self.native("AB",True,65)
        reply, receipt = self.apply(broad,strict,self.native("A",True,1),self.native("AB",False,3),
                                    self.native(None,False,3),self.native(None,True,74),
                                    self.native("AB",False,2,alias=True),verify=True)
        self.assertFalse(reply["isError"],receipt)
        ids = [self.first_id,self.first_id+1]
        reply, result = call(self.binary,self.graph,"verify",{})
        self.assertFalse(reply["isError"],result)
        self.assertEqual(result["structural"],ids)
        self.assertEqual(len(receipt["verified_requirements"]),6)
        reply, selection = call(self.binary,self.graph,"nodes",dict(ids=ids,incoming_to=self.a,file_sizes_only=True))
        self.assertFalse(reply["isError"],selection)
        self.assertEqual(selection["nodes"][1]["node"]["file_read_limits"],strict["file_read_limits"])
        self.assertTrue(any(item["id"]==ids[1] for item in selection["incoming"]["sources"]))

    def test_zero_budget_allows_only_empty_files(self):
        reply, outcome = self.apply(self.policy(dict(parameter=self.a,max_bytes=0)),
                                    self.native("",True,0),self.native("A",True,65),verify=True)
        self.assertFalse(reply["isError"],outcome)
        self.assertEqual(len(outcome["verified_requirements"]),2)

    def double_read(self, revision=1, next_id=None):
        original = json.loads(self.graph.read_bytes())
        current = original["nodes"][str(self.entry)]
        e = GraphEdits(revision,self.first_id if next_id is None else next_id)
        first_pass = e.node("call",function=self.other,args=[e.read(self.a)])
        first_length = e.node("let",name="prefix_length",ty="i32",value=first_pass)
        combined = e.binary("add",e.read(first_length),self.length)
        return [
            *e.requests[1:],dict(op="replace",id=current["body"],node=dict(kind="block",statements=[first_length])),
            dict(op="replace",id=self.entry,node=dict(current,result=combined)),
        ]

    def test_per_invocation_limit_is_shared_by_calls_and_applied_at_each_read(self):
        rule = self.policy(
            dict(parameter=self.a,max_bytes=3),
            dict(parameter=self.a,max_bytes=4,scope="per_invocation"),
        )
        test_cases = (
            self.native("AB",True,4),
            self.native("ABC",True,65),
            self.native("ABC",False,6),
            self.native("ABCD",False,65),
            self.native("",True,0),
            self.native("ABC",False,6,alias=True),
        )
        response, receipt = call(self.binary,self.graph,"apply",dict(revision=1,verify=True,edits=[
            *self.double_read(),
            *(dict(op="insert",node=node) for node in (rule,*test_cases)),
        ]))
        self.assertFalse(response["isError"],receipt)
        self.assertEqual(len(receipt["verified_requirements"]),len(test_cases))

    def test_shared_total_combines_with_independent_argument_limits(self):
        rule = self.policy(
            dict(max_bytes=3),
            dict(max_bytes=5,scope="per_invocation"),
            dict(parameter=self.a,max_bytes=3,scope="per_invocation"),
        )
        test_cases = (
            self.native("AB",False,5),
            self.native("ABC",False,65),
            self.native("AB",True,65),
            self.native("AB",False,4,alias=True),
            self.native("ABCD",False,65),
            self.native("",False,65,second="WXYZ"),
            self.native("",False,0,second=""),
        )
        response, receipt = call(self.binary,self.graph,"apply",dict(revision=1,verify=True,edits=[
            *self.double_read(),
            *(dict(op="insert",node=node) for node in (rule,*test_cases)),
        ]))
        self.assertFalse(response["isError"],receipt)
        self.assertEqual(len(receipt["verified_requirements"]),len(test_cases))
        added = receipt["inserted"][-(len(test_cases)+1)]["id"]
        response, result = call(self.binary,self.graph,"nodes",{"ids":[added]})
        self.assertFalse(response["isError"],result)
        self.assertEqual(result["nodes"][0]["node"]["file_read_limits"],rule["file_read_limits"])

    def test_later_file_read_is_subject_to_the_saved_total(self):
        rule = self.policy(dict(max_bytes=5,scope="per_invocation"))
        unchanged = self.native("",False,3)
        response, result = self.apply(rule,unchanged,verify=True)
        self.assertFalse(response["isError"],result)
        policy_id = str(self.first_id)
        before = json.loads(self.graph.read_bytes())["nodes"][policy_id]
        cases = [self.native("AB",False,5),self.native("ABC",False,65)]
        response, result = call(self.binary,self.graph,"apply",dict(revision=2,verify=True,edits=[
            *self.double_read(revision=2,next_id=self.first_id+2),
            *(dict(op="insert",node=node) for node in cases),
        ]))
        self.assertFalse(response["isError"],result)
        self.assertEqual(len(result["verified_requirements"]),3)
        self.assertEqual(json.loads(self.graph.read_bytes())["nodes"][policy_id],before)

    def test_reuses_executable_observations_only_for_the_same_program_and_fixture(self):
        first = self.native("A",True,1)
        second = self.native("A",False,3)
        duplicate = dict(first,statement="This is another assertion on the first native run")
        response, receipt = self.apply(first,second,duplicate,verify=True)
        self.assertFalse(response["isError"],receipt)
        note = dict(kind="requirement",statement="Record another maintenance note",targets=[self.entry])
        new_check = dict(first,statement="Check the same fixture in one more saved requirement")
        bad = dict(first,files=dict(first["files"],expect={"b":"wrong bytes"}))
        policy = self.policy(dict(max_bytes=3))
        verify = ("verify",dict(reuse=True))

        def edit(revision, node):
            return ("apply",dict(revision=revision,verify=True,reuse=True,
                                 edits=[dict(op="insert",node=node)]))

        _, events, results = exchange(self.binary,self.graph,[
            verify,verify,edit(2,note),edit(3,new_check),edit(4,bad),verify,edit(4,policy),verify,
        ])
        self.assertEqual([event["result"]["isError"] for event in events],
                         [False,False,False,False,True,False,False,False])
        self.assertEqual([result.get("reused_executable_checks") for result in results],
                         [0,3,3,1,None,4,0,4])
        cold,warm,*_ = results
        self.assertEqual(cold["runs"],warm["runs"])
        self.assertEqual(cold["checks"],warm["checks"])
        self.assertEqual([case["run"] for case in warm["checks"]],[0,1,0])
        self.assertEqual(results[4]["diagnostics"][0]["code"],"acceptance_failed")
        self.assertEqual(results[5]["revision"],4)
        response, cold_again = call(self.binary,self.graph,"verify",dict(reuse=True))
        self.assertFalse(response["isError"],cold_again)
        self.assertEqual(cold_again["reused_executable_checks"],0)
        self.assertEqual(cold_again["checks"],results[-1]["checks"])

    def test_invalid_limit_scope_keeps_the_previous_program(self):
        before = self.graph.read_bytes()
        good = dict(parameter=self.a,max_bytes=2)
        for rule in (
            self.policy(good,target=self.other),
            self.policy(dict(parameter=self.pick,max_bytes=2)),
            self.policy(good,dict(good,max_bytes=3)),
            self.policy(dict(max_bytes=2),dict(max_bytes=3)),
            self.policy(dict(parameter=self.a,max_bytes=8*1024*1024+1)),
        ):
            with self.subTest(rule=rule):
                reply, verdict = self.apply(rule)
                self.assertTrue(reply["isError"],verdict)
                self.assertEqual(verdict["diagnostics"][0]["code"],"invalid_file_read_limit")
                self.assertEqual(self.graph.read_bytes(),before)
