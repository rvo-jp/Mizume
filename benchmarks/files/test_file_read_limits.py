"""Verify bounded file capabilities through parameter forwarding and path returns."""
import json
from pathlib import Path
from subprocess import run
import tempfile
import unittest

from benchmarks.recovery.history_recovery_trials import git
from benchmarks.support import GraphEdits, call, exchange, regression_binary


class FileReadLimitTests(unittest.TestCase):
    binary = regression_binary()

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
        self.b = e.node("parameter",name="second",ty="path")
        self.pick = e.node("parameter",name="pick_first",ty="bool")
        derived = e.node("call",function=select,args=[e.read(self.a),e.read(self.b),e.read(self.pick)])
        self.length = e.node("call",function=read,args=[derived])
        self.entry = e.function("main", [self.a,self.b,self.pick], self.length)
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

    def test_large_read_policy_preserves_the_byte_buffer_ceiling(self):
        buffer_limit = 8 * 1024 * 1024
        reply, report = self.apply(self.policy(dict(parameter=self.a, max_bytes=buffer_limit + 1)))
        self.assertFalse(reply["isError"], report)
        reply, report = call(self.binary, self.graph, "build", dict(output="buffered"))
        self.assertFalse(reply["isError"], report)
        root = self.graph.parent
        source = root / "input"
        source.write_bytes(b"A" * buffer_limit)
        command = [root / "buffered", source, source, "true"]
        self.assertEqual(run(command, timeout=5).returncode, 0)
        with source.open("ab") as file:
            file.write(b"A")
        self.assertEqual(run(command, timeout=5).returncode, 65)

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

    def test_review_checks_effective_limits_when_an_ordinary_example_still_passes(self):
        def scoped(size, parameter=None):
            bound = dict(max_bytes=size,scope="per_invocation")
            return bound if parameter is None else dict(bound,parameter=parameter)

        original = self.policy(dict(max_bytes=6), scoped(8), scoped(4,self.a))
        edits = [*self.double_read(),
                 *(dict(op="insert",node=node) for node in (original,self.native("",False,3)))]
        response, seed = call(self.binary,self.graph,"apply",dict(revision=1,verify=True,edits=edits))
        self.assertFalse(response["isError"],seed)
        policy, example = [row["id"] for row in seed["inserted"][-2:]]
        base = self.graph.with_name("base.spg.json")
        base.write_bytes(self.graph.read_bytes())

        def amend(revision, *edits, verify=True):
            response, receipt = call(self.binary,self.graph,"apply",dict(revision=revision,verify=verify,edits=edits))
            self.assertFalse(response["isError"],receipt)
            return receipt

        def release(rule):
            return dict(op="set_requirement_retained",id=rule,retained=False)

        def replace(*limits):
            return dict(op="replace",id=policy,node=self.policy(*limits))

        def review():
            response, report = call(self.binary,self.graph,"review",dict(base=base.name,section="prior_rules"))
            self.assertFalse(response["isError"],report)
            self.assertEqual(report["checked"]["native"],"not_run")
            item, = report["items"]
            self.assertEqual(item["id"],policy)
            self.assertEqual(item["read_limits"]["total"],3)
            return item

        # The two independent ceilings preserve the old shared ceiling by their sum.
        amend(2,release(policy),replace(scoped(4,self.a),scoped(4,self.b)))
        preserved = review()
        self.assertEqual(preserved["status"],"passed")
        self.assertEqual([i["effective_max_bytes"] for i in preserved["read_limits"]["items"]],[4,8,4])

        ordinary = amend(3,release(policy),replace(scoped(5,self.a),scoped(4,self.b)))
        self.assertEqual(ordinary["verified_requirements"],[example])
        widened = review()
        self.assertEqual((widened["status"],widened["read_limits"]["widened"]),("failed",2))
        self.assertEqual(widened["read_limits"]["items"], [
            dict(scoped(8),status="failed",effective_max_bytes=9),
            dict(scoped(4,self.a),status="failed",effective_max_bytes=5),
            dict(max_bytes=6,status="passed",effective_max_bytes=5),
        ])

        # In a separate run the predicted weakening is visible through the native boundary.
        old = base.with_name("old-with-probe.spg.json")
        old.write_bytes(base.read_bytes())
        for snapshot, revision, expected in ((old,2,65),(self.graph,4,9)):
            probe = dict(op="insert",node=self.native("ABCDE",False,expected,second="WXYZ"))
            response, result = call(self.binary,snapshot,"apply",dict(revision=revision,verify=True,edits=[probe]))
            self.assertFalse(response["isError"],result)

        probe_id = result["inserted"][0]["id"]
        amend(5,release(policy),replace(dict(max_bytes=0,parameter=self.a),scoped(6,self.b)),
              release(probe_id),dict(op="remove",id=probe_id))
        zero = review()
        self.assertEqual(zero["status"],"passed")
        self.assertEqual([i["effective_max_bytes"] for i in zero["read_limits"]["items"]],[6,6,0])
        amend(6,release(policy),dict(op="remove",id=policy))
        unrestricted = review()
        self.assertEqual(unrestricted["read_limits"]["widened"],3)
        self.assertEqual(sum(item.get("unbounded",False) for item in unrestricted["read_limits"]["items"]),2)

        amend(7,release(example),dict(op="remove",id=example),
              dict(op="set_entry",entry=self.other),verify=False)
        unavailable = review()
        self.assertEqual((unavailable["status"],unavailable["read_limits"]["unavailable"]),("not_run",3))

    def test_preservation_keeps_the_read_limit_at_the_public_argument_position(self):
        original_rule = self.policy(dict(parameter=self.a, max_bytes=1))
        ordinary_example = self.native("A", True, 1, second="B")
        reply, receipt = self.apply(original_rule, ordinary_example, verify=True)
        self.assertFalse(reply["isError"], receipt)
        root = self.graph.parent
        git(root, "init", "-b", "main", "--quiet")
        git(root, "add", self.graph.name)
        git(root, "commit", "--quiet", "-m", "Bound the first public file argument")
        approved = git(root, "rev-parse", "HEAD").decode().strip()
        original = self.graph.read_bytes()
        nodes = json.loads(original)["nodes"]
        entry = nodes[str(self.entry)]
        select_id = nodes[str(self.length)]["args"][0]
        select = nodes[str(select_id)]
        first_arg, second_arg, chosen = select["args"]
        swapped = [
            dict(op="replace", id=self.entry, node=dict(entry, params=[self.b, self.a, self.pick])),
            dict(op="replace", id=select_id, node=dict(select, args=[second_arg, first_arg, chosen])),
        ]

        def deliver(name, edits):
            return call(self.binary, self.graph, "deliver", dict(
                revision=2, preserve_from=approved, output=name, edits=edits))

        reply, receipt = deliver("loosened", swapped)
        self.assertTrue(reply["isError"], receipt)
        diagnostic, = receipt["diagnostics"]
        self.assertEqual(diagnostic["code"], "release_preservation_failed")
        evidence = diagnostic["release_preservation"]
        self.assertEqual(evidence["checks"]["old_examples"]["passed"], 1)
        limit, = evidence["items"][0]["read_limits"]["items"]
        self.assertEqual(limit["parameter"], self.a)
        self.assertEqual(limit["candidate_parameter"], self.b)
        self.assertEqual(limit["status"], "failed")
        self.assertEqual(self.graph.read_bytes(), original)
        self.assertFalse((root / "loosened").exists())

        same_ceiling = self.policy(dict(parameter=self.b, max_bytes=1))
        reply, receipt = deliver("restored", [*swapped, dict(op="insert", node=same_ceiling)])
        self.assertFalse(reply["isError"], receipt)
        (root / "oversized").write_bytes(b"AB")
        (root / "small").write_bytes(b"B")
        process = run([root / "restored", "oversized", "small", "true"], cwd=root, timeout=5)
        self.assertEqual(process.returncode, 65)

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
        ):
            with self.subTest(rule=rule):
                reply, verdict = self.apply(rule)
                self.assertTrue(reply["isError"],verdict)
                self.assertEqual(verdict["diagnostics"][0]["code"],"invalid_file_read_limit")
                self.assertEqual(self.graph.read_bytes(),before)
