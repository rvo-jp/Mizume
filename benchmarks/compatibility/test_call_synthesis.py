"""Exercise constrained call construction, ambiguity and unobserved candidates."""
import json
import os
from pathlib import Path
from shutil import which
import tempfile
import unittest
from unittest.mock import patch

from benchmarks.compatibility.crc32c.crc32c_table_proof import blank_traversal
from benchmarks.support import GraphEdits, call, exchange, git, regression_binary


class CallSynthesisTests(unittest.TestCase):
    binary = regression_binary()

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.graph = Path(directory.name)/"application.spg.json"
        self.edits = GraphEdits()

    def prepare(self, candidate="negative", cases=(0,), retained=True, mixed_boundary=False):
        e = self.edits
        x, = e.parameters(("x",))
        identity = e.function("identity", [x], e.read(x))
        y, = e.parameters(("x",))
        if candidate == "loop":
            loop = e.node("while", condition=e.node("bool",value=True), body=e.node("block",statements=[]))
            second = e.node("function", name="wait_forever", params=[y], returns="i32",
                            body=e.node("block",statements=[loop]), result=e.read(y))
        else:
            second = e.function("negate", [y], e.binary("subtract",e.integer(0),e.read(y)))
        unsupported, = e.parameters(("x",))
        incomplete = e.function("unfinished", [unsupported], e.node("hole",ty="i32"))
        library = e.node("module",name="math",functions=[identity,second,incomplete],
                         exports=[identity,second,incomplete])
        arg, = e.parameters(("x",))
        hole = e.node("hole",ty="i32")
        target = e.function("published", [arg], hole)
        e.node("module",name="client",functions=[target],exports=[target])
        examples = [e.node("requirement", statement="Check the published entry", targets=[target],
                           retained=retained, inputs=[input_], expected_result=input_)
                    for input_ in cases]
        if mixed_boundary:
            export = e.node("c_export", symbol="published", function=target, arity=1)
            e.node("requirement", statement="Keep the published C result", targets=[export],
                   inputs=[17], expected_result=17, retained=True)
        first_observation = e.node("requirement",statement="Identity at 17",targets=[identity],
                                   inputs=[17],expected_result=17)
        if candidate!="loop":
            e.node("requirement",statement="Negate at 17",targets=[second],
                   inputs=[17],expected_result=-17)
        e.commit(self.binary,self.graph)
        return target,library,identity,second,hole,examples,first_observation,arg

    def apply(self, revision, *edits):
        return call(self.binary,self.graph,"apply",dict(revision=revision,edits=edits))

    def test_uses_a_saved_disagreement_to_finish_after_one_answer(self):
        target,library,identity,negative,hole,initial,from_example,param = self.prepare()
        solve = dict(op="complete_call",function=target,library=library)
        before = self.graph.read_bytes()
        reply,result = self.apply(1,solve)
        self.assertTrue(reply["isError"],result)
        diagnostic, = result["diagnostics"]
        self.assertEqual(diagnostic["code"],"ambiguous_synthesis")
        self.assertEqual(diagnostic["call_synthesis"],{
            "candidate_count":2,"passing":[identity,negative],"inconclusive":[],
            "separating_example":{
                "from_requirement":from_example,"input_count":1,
                "returns":[dict(function=identity,actual=17),dict(function=negative,actual=-17)],
            },
        })
        self.assertEqual(self.graph.read_bytes(),before)
        reply,added = self.apply(1,dict(op="derive_example",from_requirement=from_example,
                                      function=target,statement="Use negative polarity",inputs=[dict(from_input=0)],
                                      expected_result=-17,retained=True))
        self.assertFalse(reply["isError"],added)
        reply,finished = self.apply(2,solve)
        self.assertFalse(reply["isError"],finished)
        self.assertEqual(finished["completed_call"],dict(function=target,hole=hole,callee=negative,native_trials=2))
        self.assertTrue(set(initial).issubset(finished["verified_requirements"]))
        self.assertIn(added["inserted"][0]["id"],finished["verified_requirements"])
        state = json.loads(self.graph.read_bytes())["nodes"]
        expression = state[str(hole)]
        self.assertEqual(expression["function"],negative)
        operand, = expression["args"]
        self.assertEqual(state[str(operand)],dict(kind="read",binding=param))

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
    def test_a_retained_caller_selects_the_helper_without_reusing_caller_inputs(self):
        e = self.edits

        def shifted(name, delta):
            arg, = e.parameters(("value",))
            expr = e.binary("add", e.read(arg), e.integer(delta))
            return e.function(name, [arg], expr), expr

        former, _ = shifted("original_worker", 1)
        arg, = e.parameters(("value",))
        read = e.read(arg)
        body = e.node("call", function=former, args=[read])
        target = e.function("worker", [arg], body)
        options = [shifted(f"candidate_{delta}", delta)[0] for delta in (2, 3, 1, 4)]
        library = e.node("module", name="library", functions=options, exports=options)
        param, = e.parameters(("client_input",))
        rerouted = e.binary("add", e.read(param), e.integer(10))
        invoked = e.node("call", function=target, args=[rerouted])
        consumer = e.function("client", [param], e.binary("add", invoked, e.integer(100)))
        module = e.node("module", name="api", functions=[former, target, consumer], exports=[target, consumer])
        e.commit(self.binary, self.graph)
        git(self.graph.parent, "init", "--quiet")
        git(self.graph.parent, "add", self.graph.name)
        git(self.graph.parent, "commit", "--quiet", "-m", "Approve worker and downstream client")
        approved = git(self.graph.parent, "rev-parse", "HEAD").stdout.strip()
        before = self.graph.read_bytes()

        def preserve(function):
            return dict(op="insert", node=dict(kind="requirement", retained=True,
                        statement="Keep the approved behavior", targets=[function],
                        preserve_result_from=approved))

        hole = dict(op="replace", id=body, node=dict(kind="hole", ty="i32"))
        choose = dict(op="complete_call", function=target, library=library)
        cases = (
            ([], consumer, []),
            ([], consumer, [preserve(target)]),
            ([hole, dict(op="remove", id=read)], module, []),
        )
        for change, approved_scope, extra in cases:
            reply, report = self.apply(1, *change, preserve(approved_scope), *extra)
            self.assertFalse(reply["isError"], report)
            reply, report = self.apply(2, choose)
            self.assertFalse(reply["isError"], report)
            selected = report["completed_call"]
            self.assertEqual(selected["callee"], options[2])
            self.assertEqual(selected["eliminated_by_equivalence"], 3)
            self.assertNotIn("eliminated_by_shared_counterexample", selected)
            self.assertEqual(selected["hole" if change else "call"], body)
            reply, verified = call(self.binary, self.graph, "verify", dict(strict=True))
            self.assertFalse(reply["isError"], verified)
            self.graph.write_bytes(before)

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
    def test_replacing_a_byte_update_requires_approval_and_a_unique_match(self):
        e = self.edits
        functions = []
        for name in ("original", "first", "second"):
            state, octet = e.parameters(("state","octet"))
            result = e.binary("add",e.read(state),e.read(octet))
            functions.append(e.function(name,[state,octet],result))
        original, first, second = functions
        target, _, _, _ = e.byte_fold("accumulate",original)
        library = e.node("module",name="updates",functions=[first,second],exports=[first,second])
        e.node("module",name="api",functions=[original,target],exports=[target])
        e.commit(self.binary,self.graph)
        before = self.graph.read_bytes()
        select = dict(op="complete_call",function=target,library=library)
        reply, refused = self.apply(1,select)
        self.assertTrue(reply["isError"],refused)
        self.assertEqual(refused["diagnostics"][0]["code"],"missing_synthesis_equivalence")
        self.assertEqual(self.graph.read_bytes(),before)
        git(self.graph.parent,"init","--quiet")
        git(self.graph.parent,"add",self.graph.name)
        git(self.graph.parent,"commit","--quiet","-m","Approve the original byte traversal")
        base = git(self.graph.parent,"rev-parse","HEAD").stdout.strip()
        rule = dict(op="insert",node=dict(kind="requirement",statement="Preserve the accumulation",
                    retained=True,targets=[target],preserve_result_from=base))
        reply, accepted = self.apply(1,rule)
        self.assertFalse(reply["isError"],accepted)
        before = self.graph.read_bytes()
        reply, refused = self.apply(2,select)
        self.assertTrue(reply["isError"],refused)
        diagnostic, = refused["diagnostics"]
        self.assertEqual(diagnostic["code"],"ambiguous_synthesis")
        self.assertEqual(diagnostic["call_synthesis"]["passing"],[first,second])
        self.assertNotIn("separating_example",diagnostic["call_synthesis"])
        self.assertEqual(self.graph.read_bytes(),before)
        _, discard = blank_traversal(self.binary,self.graph,target)
        reply, accepted = self.apply(2,*discard)
        self.assertFalse(reply["isError"],accepted)
        before = self.graph.read_bytes()
        reply, refused = self.apply(3,dict(select,byte_fold=True))
        self.assertTrue(reply["isError"],refused)
        self.assertEqual(refused["diagnostics"][0]["code"],"ambiguous_synthesis")
        self.assertEqual(self.graph.read_bytes(),before)

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
    def test_one_native_witness_separates_four_passing_candidates(self):
        e = self.edits
        factors = (1,3,5,7)
        functions = []
        for factor in factors:
            source, = e.parameters(("value",))
            scaled = e.binary("multiply",e.read(source),e.integer(factor))
            functions.append(e.function(f"scale_{factor}",[source],scaled))
        library = e.node("module",name="variants",functions=functions,exports=functions)
        arg, = e.parameters(("value",))
        target = e.function("selected",[arg],e.node("hole",ty="i32"))
        e.node("module",name="api",functions=[target],exports=[target])
        e.node("requirement",statement="Map zero to zero",targets=[target],
               retained=True,inputs=[0],expected_result=0)
        e.commit(self.binary,self.graph)
        before = self.graph.read_bytes()
        request = dict(op="complete_call",function=target,library=library)

        with patch.dict(os.environ, {"MIZUME_Z3": str(self.graph.parent / "missing-solver")}):
            reply, absent = self.apply(1,request)
        self.assertTrue(reply["isError"],absent)
        self.assertEqual(absent["diagnostics"][0]["call_synthesis"]["passing"],functions)
        self.assertNotIn("computed_example",absent["diagnostics"][0]["call_synthesis"])

        reply, pending = self.apply(1,request)
        self.assertTrue(reply["isError"],pending)
        self.assertEqual(pending["diagnostics"][0]["code"],"ambiguous_synthesis")
        self.assertEqual(self.graph.read_bytes(),before)
        example = pending["diagnostics"][0]["call_synthesis"]["computed_example"]
        self.assertEqual(example["max_remaining"],1)
        argument, = example["inputs"]
        expected = [(factor*argument + (1<<31)) % (1<<32) - (1<<31) for factor in factors]
        self.assertEqual(example["returns"],[dict(function=id,actual=value)
                                             for id,value in zip(functions,expected,strict=True)])
        approved = dict(op="insert",node=dict(kind="requirement",
                        statement="Use the fifth multiple",targets=[target],
                        retained=True,inputs=[argument],expected_result=expected[2]))
        reply, accepted = self.apply(1,approved,request)
        self.assertFalse(reply["isError"],accepted)
        self.assertEqual(accepted["completed_call"]["callee"],functions[2])

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
    def test_equivalent_candidate_results_leave_implementation_choice_open(self):
        e = self.edits
        variants = []
        for op in ("add","subtract","bit_xor"):
            parameter, = e.parameters(("value",))
            result = e.binary(op,e.read(parameter),e.integer(0))
            variants.append(e.function(op,[parameter],result))
        library = e.node("module",name="variants",functions=variants,exports=variants)
        arg, = e.parameters(("value",))
        target = e.function("selected",[arg],e.node("hole",ty="i32"))
        e.node("module",name="api",functions=[target],exports=[target])
        e.node("requirement",statement="Keep the value",targets=[target],
               retained=True,inputs=[-17],expected_result=-17)
        e.commit(self.binary,self.graph)
        before = self.graph.read_bytes()
        request = dict(op="complete_call",function=target,library=library)
        result, pending = self.apply(1,request)
        self.assertTrue(result["isError"],pending)
        self.assertEqual(pending["diagnostics"][0]["code"],"ambiguous_synthesis")
        evidence = pending["diagnostics"][0]["call_synthesis"]
        self.assertEqual(evidence["passing"],variants)
        self.assertTrue(evidence["equivalent_results"])
        self.assertNotIn("computed_example",evidence)
        self.assertEqual(self.graph.read_bytes(),before)

    def test_refuses_to_choose_when_a_candidate_does_not_return(self):
        target,library,identity,waiting,*_ = self.prepare(candidate="loop",cases=(0,1,2))
        before = self.graph.read_bytes()
        reply,result = self.apply(1,dict(op="complete_call",function=target,library=library))
        self.assertTrue(reply["isError"],result)
        diagnostic, = result["diagnostics"]
        self.assertEqual(diagnostic["code"],"synthesis_inconclusive")
        self.assertEqual(diagnostic["call_synthesis"]["inconclusive"],[waiting])
        self.assertEqual(diagnostic["call_synthesis"]["passing"],[identity])
        self.assertEqual(diagnostic["call_synthesis"]["native_failure"], {
            "candidate": waiting, "phase": "candidate_check", "stage": "return_batch",
            "boundary": "direct", "execution": {"status": "timed_out"},
        })
        self.assertEqual(self.graph.read_bytes(),before)

    def test_reports_both_boundaries_when_a_mixed_batch_does_not_return(self):
        target, library, identity, waiting, *_ = self.prepare(candidate="loop", mixed_boundary=True)
        before = self.graph.read_bytes()
        reply, result = self.apply(1, dict(op="complete_call", function=target, library=library))
        self.assertTrue(reply["isError"], result)
        diagnostic, = result["diagnostics"]
        self.assertEqual(diagnostic["code"], "synthesis_inconclusive")
        self.assertEqual(diagnostic["call_synthesis"]["passing"], [identity])
        self.assertEqual(diagnostic["call_synthesis"]["inconclusive"], [waiting])
        self.assertEqual(diagnostic["call_synthesis"]["native_failure"], {
            "candidate": waiting, "phase": "candidate_check", "stage": "return_batch",
            "boundary": "mixed", "execution": {"status": "timed_out"},
        })
        self.assertEqual(self.graph.read_bytes(), before)

    def test_requires_retained_direct_examples(self):
        target,library,*_ = self.prepare(retained=False)
        before = self.graph.read_bytes()
        reply,result = self.apply(1,dict(op="complete_call",function=target,library=library))
        self.assertTrue(reply["isError"],result)
        self.assertEqual(result["diagnostics"][0]["code"],"missing_synthesis_examples")
        self.assertEqual(self.graph.read_bytes(),before)

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"),"requires Z3")
    def test_approved_equivalence_can_complete_a_call_without_native_examples(self):
        e = self.edits
        arg, = e.parameters(("number",))
        original_result = e.read(arg)
        target = e.function("published",[arg],original_result)
        e.node("module",name="public_api",functions=[target],exports=[target])
        input_id, = e.parameters(("number",))
        identity = e.function("identity",[input_id],e.read(input_id))
        difference, = e.parameters(("number",))
        negation = e.function("negation",[difference],e.binary("subtract",e.integer(0),e.read(difference)))
        library = e.node("module",name="alternatives",functions=[identity,negation],exports=[identity,negation])
        e.commit(self.binary,self.graph)
        git(self.graph.parent,"init","--quiet")
        git(self.graph.parent,"add","--",self.graph.name)
        git(self.graph.parent,"commit","--quiet","-m","Approve every result")
        approved = git(self.graph.parent,"rev-parse","HEAD").stdout.strip()
        pending = dict(op="replace",id=original_result,node=dict(kind="hole",ty="i32"))
        rule = dict(op="insert",node=dict(kind="requirement",statement="Keep the approved identity function",
                    targets=[target],retained=True,preserve_result_from=approved))
        reply, staged = self.apply(1,pending,rule)
        self.assertFalse(reply["isError"],staged)
        requirement = staged["inserted"][0]["id"]
        solve = dict(op="complete_call",function=target,library=library)
        before = self.graph.read_bytes()
        with patch.dict(os.environ,{"MIZUME_Z3":str(self.graph.with_name("missing-z3"))}):
            reply, blocked = self.apply(2,solve)
        self.assertTrue(reply["isError"],blocked)
        diagnostic, = blocked["diagnostics"]
        self.assertEqual(diagnostic["code"],"synthesis_inconclusive")
        self.assertEqual(diagnostic["call_synthesis"]["inconclusive"],[identity,negation])
        self.assertEqual(diagnostic["result_equivalence"]["check"]["reason"],"solver_unavailable")
        self.assertEqual(self.graph.read_bytes(),before)

        reply, done = self.apply(2,solve)
        self.assertFalse(reply["isError"],done)
        self.assertEqual(done["completed_call"],dict(function=target,hole=original_result,callee=identity,
                         native_trials=0,equivalence_trials=2,eliminated_by_equivalence=1))
        self.assertEqual(done["verified_result_equivalence"],[requirement])
        self.assertEqual(done["verified_requirements"],[])

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
    def test_reuses_a_counterexample_without_accepting_an_unproved_candidate(self):
        e = self.edits
        public_arg, = e.parameters(("value",))
        result = e.read(public_arg)
        target = e.function("published", [public_arg], result)
        e.node("module", name="api", functions=[target], exports=[target])

        def broken(name, input_value):
            arg, = e.parameters(("value",))
            output = e.node("let", name="chosen", ty="i32", value=e.read(arg))
            set_wrong = e.node("set", binding=output, value=e.integer(99))
            wrong_here = e.binary("equal", e.read(arg), e.integer(input_value))
            decision = e.node("if", condition=wrong_here,
                              then_block=e.node("block", statements=[set_wrong]),
                              else_block=e.node("block", statements=[]))
            return e.node("function", name=name, params=[arg], returns="i32", result=e.read(output),
                          body=e.node("block", statements=[output, decision]))

        first = broken("wrong_at_zero", 0)
        unrelated_failure = broken("wrong_at_one", 1)
        prunable = broken("also_wrong_at_zero", 0)
        arg, = e.parameters(("value",))
        identity = e.function("identity", [arg], e.read(arg))
        arg, = e.parameters(("value",))
        loop = e.node("while", condition=e.node("bool", value=True),
                      body=e.node("block", statements=[]))
        wait = e.node("function", name="wait", params=[arg], returns="i32", result=e.read(arg),
                      body=e.node("block", statements=[loop]))

        candidates = [first, unrelated_failure, prunable, identity]
        variants = dict(kind="module", name="alternatives", functions=[*candidates, wait],
                        exports=candidates)
        library = e.node(**variants)
        e.commit(self.binary, self.graph)
        git(self.graph.parent, "init", "--quiet")
        git(self.graph.parent, "add", "--", self.graph.name)
        git(self.graph.parent, "commit", "--quiet", "-m", "Approve the original result")
        approved = git(self.graph.parent, "rev-parse", "HEAD").stdout.strip()
        rule = dict(op="insert", node=dict(kind="requirement", statement="Preserve identity",
                    retained=True, targets=[target], preserve_result_from=approved))
        hole = dict(op="replace", id=result, node=dict(kind="hole", ty="i32"))
        enable_wait = dict(op="replace", id=library, node=dict(variants, exports=[*candidates, wait]))
        reply, staged = self.apply(1, hole, enable_wait)
        self.assertFalse(reply["isError"], staged)
        solve = dict(op="complete_call", function=target, library=library)
        saved = self.graph.read_bytes()
        reply, unresolved = self.apply(2, rule, solve)
        self.assertTrue(reply["isError"], unresolved)
        diagnostic, = unresolved["diagnostics"]
        self.assertEqual(diagnostic["code"], "synthesis_inconclusive")
        self.assertEqual(diagnostic["call_synthesis"]["inconclusive"], [wait], diagnostic)
        self.assertEqual(diagnostic["call_synthesis"]["passing"], [identity])
        self.assertEqual(self.graph.read_bytes(), saved)

        reply, edited = self.apply(2, dict(op="replace", id=library, node=variants))
        self.assertFalse(reply["isError"], edited)
        reply, finished = self.apply(3, rule, solve)
        self.assertFalse(reply["isError"], finished)
        info = finished["completed_call"]
        self.assertEqual(info["callee"], identity)
        self.assertEqual(info["eliminated_by_equivalence"], 2)
        self.assertEqual(info["eliminated_by_shared_counterexample"], 1)
        self.assertEqual(info["equivalence_trials"], 3)
        self.assertEqual(finished["verified_result_equivalence"], [finished["inserted"][0]["id"]])

    def test_dispatch_leaves_an_ambiguous_branch_open_and_reuses_an_observed_input(self):
        e = self.edits
        x, = e.parameters(["value"])
        identity = e.function("identity", [x], e.read(x))
        x, = e.parameters(["value"])
        zero = e.integer(0)
        negative = e.function("negate", [x], e.binary("subtract", zero, e.read(x)))
        library = e.node("module", name="math", functions=[identity, negative], exports=[identity, negative])
        flag = e.node("parameter", name="negative", ty="bool")
        x, = e.parameters(["value"])
        hole = e.node("hole", ty="i32")
        target = e.function("dispatch", [flag, x], hole)
        e.node("module", name="api", functions=[target], exports=[target])
        first = e.node("requirement", statement="Unchanged zero", targets=[target], retained=True,
                       inputs=[False, 0], expected_result=0)
        other = e.node("requirement", statement="Negative mode", targets=[target], retained=True,
                       inputs=[True, 17], expected_result=-17)
        e.commit(self.binary, self.graph)
        solve = dict(op="complete_dispatch", function=target, library=library, flag=flag)
        before = self.graph.read_bytes()
        reply, refusal = self.apply(1, solve)
        self.assertTrue(reply["isError"], refusal)
        diagnostic, = refusal["diagnostics"]
        self.assertEqual(diagnostic["code"], "ambiguous_dispatch")
        self.assertEqual(diagnostic["dispatch_synthesis"], {
            "candidate_functions": 2, "when_false": [identity, negative], "when_true": [negative],
            "distinguishing_example": {"from_requirement": other, "flag_position": 0, "flag_value": False,
                                       "returns": [{"function": identity, "actual": 17},
                                                   {"function": negative, "actual": -17}]},
        })
        self.assertEqual(self.graph.read_bytes(), before)
        reply, additional = self.apply(1, dict(op="derive_example", from_requirement=other, function=target,
                                       statement="Unchanged nonzero value", inputs=[False, dict(from_input=1)],
                                       expected_result=17, retained=True))
        self.assertFalse(reply["isError"], additional)
        reply, done = self.apply(2, dict(solve, retain_delegation="Preserve the selected polarity of each mode"))
        self.assertFalse(reply["isError"], done)
        completed = done["completed_dispatch"]
        requirement = completed.pop("delegation_requirement")
        self.assertEqual(completed, dict(function=target, hole=hole, flag=flag,
                         when_false=identity, when_true=negative, candidate_functions=2, retained_examples=3))
        self.assertEqual(done["verified_requirements"], [first, other, additional["inserted"][0]["id"]])
        before = self.graph.read_bytes()
        snapshot = json.loads(before)
        nodes = snapshot["nodes"]
        self.assertEqual(nodes[str(hole)]["kind"], "read")
        self.assertEqual(nodes[str(requirement)]["delegation"], dict(flag=flag, when_false=identity, when_true=negative))
        body = nodes[str(nodes[str(target)]["body"])]
        condition = nodes[str(body["statements"][1])]["condition"]
        reply, refusal = self.apply(3, dict(op="replace", id=condition, node=dict(kind="bool", value=True)))
        self.assertTrue(reply["isError"], refusal)
        self.assertEqual(refusal["diagnostics"][0]["code"], "delegation_mismatch")
        self.assertEqual(self.graph.read_bytes(), before)

        planned = GraphEdits(snapshot["revision"], snapshot["next_id"])
        new_flag = planned.node("parameter", name="mode", ty="bool")
        new_value, = planned.parameters(["value"])
        stub = planned.function("planned_dispatch", [new_flag, new_value], planned.node("hole", ty="i32"))
        planned.node("module", name="planned", functions=[stub], exports=[stub])
        new_rule = planned.node("requirement", statement="Planned dispatch", targets=[stub], retained=True,
                                delegation=dict(flag=new_flag, when_false=identity, when_true=negative))
        planned.node("c_import", symbol="unrelated_archive", archive="1" * 64,
                     signature=dict(params=[], returns="i32"))
        planned.commit(self.binary, self.graph)
        reply, ready = self.apply(4, dict(op="implement_delegation", requirement=new_rule))
        self.assertFalse(reply["isError"], ready)
        self.assertEqual(ready["refactorings"][0]["implemented_wrappers"], 1)
        reply, checked = call(self.binary, self.graph, "verify", {})
        self.assertFalse(reply["isError"], checked)
        self.assertEqual(checked["structural"], [requirement, new_rule])

        git(self.graph.parent, "init", "--quiet")
        git(self.graph.parent, "add", "--", self.graph.name)
        git(self.graph.parent, "commit", "--quiet", "-m", "Approve both branches")
        baseline = git(self.graph.parent, "rev-parse", "HEAD").stdout.strip()
        change = dict(op="replace", id=zero, node=dict(kind="i32", value=1))
        _, events, checks = exchange(self.binary, self.graph, [
            ("verify", {"reuse":True}), ("apply", {"revision":5,"edits":[change]}),
            ("verify", {"reuse":True}),
        ])
        self.assertTrue(all(not event["result"]["isError"] for event in events), checks)
        self.assertEqual(checks[0]["reused_function_checks"], 0)
        self.assertEqual(checks[2]["reused_function_checks"], 2)
        self.assertEqual([row["requirement"] for row in checks[2]["function_checks"] if not row["passed"]], [other])
        request = dict(base_commit=baseline, section="prior_summary", example_scope="affected", compare_baseline=True)
        reply, scope = call(self.binary, self.graph, "review", request)
        self.assertFalse(reply["isError"], scope)
        self.assertEqual(scope["example_scope"]["unchanged_dispatch_examples"], 2)
        self.assertEqual(scope["prior_summary"]["total"], 1)
        self.assertEqual(scope["items"][0]["id"], other)
        self.assertEqual(scope["baseline_comparison"]["regression"], 1)

        reply, changed = self.apply(6, dict(op="set_requirement_retained", id=requirement, retained=False),
                                    dict(op="remove", id=requirement))
        self.assertFalse(reply["isError"], changed)
        reply, scope = call(self.binary, self.graph, "review", request)
        self.assertFalse(reply["isError"], scope)
        self.assertNotIn("unchanged_dispatch_examples", scope["example_scope"])
        self.assertEqual(scope["prior_summary"]["total"], 3)
        self.assertEqual(scope["baseline_comparison"]["regression"], 1)

    def test_dispatch_does_not_treat_an_unfinished_candidate_as_a_mismatch(self):
        _, library, identity, waiting, *_ = self.prepare(candidate="loop")
        snapshot = json.loads(self.graph.read_bytes())
        e = GraphEdits(snapshot["revision"], snapshot["next_id"])
        flag = e.node("parameter", name="mode", ty="bool")
        data, = e.parameters(["data"])
        target = e.function("dispatch", [data, flag], e.node("hole", ty="i32"))
        e.node("module", name="selector", functions=[target], exports=[target])
        for value, mode in ((17, False), (23, True)):
            e.node("requirement", statement=f"Keep the result in mode {mode}", targets=[target], retained=True,
                   inputs=[value, mode], expected_result=value)
        e.commit(self.binary, self.graph)
        before = self.graph.read_bytes()
        reply, refusal = self.apply(2, dict(op="complete_dispatch", function=target, library=library, flag=flag))
        self.assertTrue(reply["isError"], refusal)
        diagnostic, = refusal["diagnostics"]
        self.assertEqual(diagnostic["code"], "dispatch_inconclusive")
        self.assertEqual(diagnostic["dispatch_synthesis"], {"candidate_functions": 2,
                         "when_true": [identity], "when_false": [identity], "inconclusive": [waiting]})
        self.assertEqual(self.graph.read_bytes(), before)
