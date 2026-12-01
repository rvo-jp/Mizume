"""Exercise automatic recovery over real Git parents through the MCP entry point."""
import json
import os
from pathlib import Path
from shutil import which
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from benchmarks.support import GraphEdits, call, exchange, regression_binary


class HistoryRecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        directory = self.repo / "project files"
        directory.mkdir()
        self.graph = directory / "current.spg.json"
        self.relative = self.graph.relative_to(self.repo).as_posix()
        self.binary = regression_binary()
        self.git("init", "--quiet")

    def git(self, *args):
        return subprocess.check_output([
            "git", "-c", "user.name=Mizume test", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args,
        ], cwd=self.repo, text=True).strip()

    def checkpoint(self, project=None):
        relative = self.relative if project is None else project.relative_to(self.repo).as_posix()
        self.git("add", "--", relative)
        self.git("commit", "--quiet", "-m", "Snapshot for recovery")
        return self.git("rev-parse", "HEAD")

    def state(self):
        return json.loads(self.graph.read_bytes())

    def apply(self, *edits):
        response, result = call(self.binary, self.graph, "apply",
                                {"revision":self.state()["revision"], "edits":list(edits)})
        self.assertFalse(response["isError"], result)

    def recover(self, **args):
        return call(self.binary, self.graph, "recover", args)

    def refusal(self, code, **args):
        saved = self.graph.read_bytes()
        response, result = self.recover(**args)
        self.assertTrue(response["isError"], result)
        self.assertIn(code, [d["code"] for d in result["diagnostics"]])
        self.assertEqual(self.graph.read_bytes(), saved)
        return result

    def seed(self, edits, function, expected, *, retained=True):
        edits.node("module", name="api", functions=[function], exports=[function])
        self.requirement = edits.node("requirement", retained=retained, statement="verified example",
                                      targets=[function], inputs=[], expected_result=expected)
        edits.commit(self.binary, self.graph)
        return self.checkpoint()

    @staticmethod
    def replace(id, kind, **fields):
        return {"op":"replace", "id":id, "node":{"kind":kind, **fields}}

    def test_selects_passing_parent_and_preserves_later_changes(self):
        e = GraphEdits()
        left, right = e.integer(7), e.integer(3)
        expression = e.binary("subtract", left, right)
        function = e.function("difference", [], expression)
        reference = self.seed(e, function, 4)
        self.apply(self.replace(expression, "binary", op="add", left=left, right=right))
        self.refusal("history_head_mismatch")
        interim = self.checkpoint()
        self.assertNotEqual(reference, interim)
        self.apply({"op":"insert","node":{"kind":"requirement","statement":"keep the new note",
                                        "targets":[function]}})
        anchor = self.checkpoint()
        faulty = self.state()
        self.refusal("stale_revision", revision=faulty["revision"] - 1)

        moved_head = self.git("commit-tree", f"{anchor}^{{tree}}", "-p", anchor,
                              "-m", "Concurrent metadata-only commit")
        shim = self.repo / "tools"
        shim.mkdir()
        git_shim = shim / "git"
        git_shim.write_text(
            """#!/bin/sh
if [ "${3-}" = rev-parse ] && [ "${5-}" = 'HEAD^{commit}' ]; then
    if [ -f "$MIZUME_TEST_ANCHOR_READ" ]; then
        "$MIZUME_TEST_REAL_GIT" update-ref HEAD "$MIZUME_TEST_NEW_HEAD" || exit
    else
        : > "$MIZUME_TEST_ANCHOR_READ" || exit
    fi
fi
exec "$MIZUME_TEST_REAL_GIT" "$@"
"""
        )
        git_shim.chmod(0o755)
        with patch.dict(os.environ, {
            "PATH": str(shim) + os.pathsep + os.environ["PATH"],
            "MIZUME_TEST_ANCHOR_READ": str(shim / "anchor-read"),
            "MIZUME_TEST_NEW_HEAD": moved_head,
            "MIZUME_TEST_REAL_GIT": which("git"),
        }):
            self.refusal("history_anchor_changed")
        self.assertEqual(self.git("rev-parse", "HEAD"), moved_head)
        self.git("update-ref", "HEAD", anchor, moved_head)

        envelope, result = self.recover()
        self.assertFalse(envelope["isError"], result)
        self.assertEqual(result["anchor_commit"], anchor)
        self.assertEqual(result["reference_commit"], reference)
        self.assertEqual(result["inspected_snapshots"], 2)
        self.assertEqual(result["snapshot_repair"]["node"], expression)
        self.assertEqual(result["verified_requirements"], [self.requirement])
        faulty["revision"] += 1
        faulty["nodes"][str(expression)]["op"] = "subtract"
        self.assertEqual(faulty, self.state())
        self.refusal("no_failing_function_example")

    def test_restores_a_c_binding_without_reverting_the_abi_or_other_changes(self):
        edits = GraphEdits()
        [parameter] = edits.parameters(["input"])
        approved = edits.function("identity", [parameter], edits.read(parameter))
        value = edits.integer(2)
        other = edits.function("independent", [], value)
        module = edits.node("module", name="api", functions=[approved, other], exports=[approved, other])
        c_signature = dict(params=["i32"], returns="i32")
        boundary = edits.node("c_export", symbol="identity", function=approved, signature=c_signature)
        requirement = edits.node("requirement", retained=True, statement="Preserve the C entry",
                                 targets=[boundary], inputs=[7], expected_result=7)
        edits.commit(self.binary, self.graph)
        ancestor = self.checkpoint()

        changes = GraphEdits(revision=1, next_id=self.state()["next_id"])
        [parameter] = changes.parameters(["input"])
        replacement = changes.function("new_wrapper", [parameter], changes.integer(0))
        independent_case = changes.node("requirement", retained=True, statement="Keep a later change",
                                        targets=[other], inputs=[], expected_result=3)
        self.apply(
            *changes.requests[1:],
            self.replace(module, "module", name="api", functions=[approved, other, replacement],
                         exports=[approved, other, replacement]),
            self.replace(boundary, "c_export", symbol="identity", function=replacement, signature=c_signature),
            self.replace(value, "i32", value=3),
        )
        self.checkpoint()
        broken = self.state()
        envelope, result = self.recover()
        self.assertFalse(envelope["isError"], result)
        self.assertEqual(result["reference_commit"], ancestor)
        self.assertEqual(result["snapshot_repair"]["node"], boundary)
        self.assertEqual(result["restored_c_binding"], dict(
            declaration=boundary, symbol="identity",
            previous_function=replacement, restored_function=approved))
        self.assertCountEqual(result["verified_requirements"], [requirement, independent_case])
        broken["revision"] += 1
        broken["nodes"][str(boundary)]["function"] = approved
        self.assertEqual(self.state(), broken)

        self.checkpoint()
        self.apply(self.replace(boundary, "c_export", symbol="identity", function=replacement,
                                signature=dict(params=["u32"], returns="u32")))
        self.checkpoint()
        self.refusal("no_snapshot_repair")

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
    def test_recovery_receipt_reports_retained_proofs_checked_before_commit(self):
        e = GraphEdits()
        literal = e.integer(5)
        function = e.function("observed", [], literal)
        reference = self.seed(e, function, 5)
        proof = self.state()["next_id"]
        self.apply(dict(op="insert", node=dict(kind="requirement", retained=True,
                        statement="Preserve the result for all inputs", targets=[function],
                        preserve_result_from=reference)))
        self.checkpoint()
        self.apply(self.replace(literal, "i32", value=7))
        self.checkpoint()
        response, result = self.recover()
        self.assertFalse(response["isError"], result)
        self.assertEqual(result["verified_requirements"], [self.requirement])
        self.assertEqual(result["verified_result_equivalence"], [proof])
        self.assertEqual(result["revision"], self.state()["revision"])

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"),"requires Z3")
    def test_refuses_runtime_repair_that_violates_a_retained_result(self):
        e = GraphEdits()
        value = e.integer(5)
        function = e.function("observed",[],value)
        self.seed(e,function,5)
        self.apply(self.replace(value,"i32",value=7))
        result_reference = self.checkpoint()
        approved = dict(kind="requirement",statement="Keep the separately approved result",
                        retained=True,targets=[function],preserve_result_from=result_reference)
        self.apply(dict(op="insert",node=approved))
        self.checkpoint()
        report = self.refusal("result_equivalence_failed")
        [diagnostic] = report["diagnostics"]
        witness = diagnostic["result_equivalence"]
        self.assertEqual((witness["function"],witness["baseline_result"],witness["candidate_result"]),
                         (function,7,5))

    def test_historical_native_review_reuse_is_reset_by_new_revision(self):
        e = GraphEdits()
        value = e.integer(7)
        function = e.function("observed", [], value)
        reference = self.seed(e, function, 7)
        self.apply(self.replace(value, "i32", value=8))
        request = dict(base_commit=reference, section="prior_summary", example_scope="affected",
                       compare_baseline=True, reuse=True)
        changed = ("apply", dict(revision=2, edits=[self.replace(value, "i32", value=9)]))
        _, events, reports = exchange(self.binary, self.graph,
                                      [("review", request), ("review", request), changed, ("review", request)])
        self.assertTrue(all(not event["result"]["isError"] for event in events), reports)
        first, reused, _, last = reports
        self.assertEqual(first["reused_native_examples"], {"baseline": 0, "candidate": 0})
        self.assertEqual(reused["reused_native_examples"], {"baseline": 1, "candidate": 1})
        self.assertEqual(last["reused_native_examples"], {"baseline": 0, "candidate": 0})
        self.assertEqual(first["items"], reused["items"])
        self.assertEqual(first["items"][0]["observation"]["actual"], 8)
        self.assertEqual(last["items"][0]["observation"]["actual"], 9)

    def test_keeps_ambiguity_at_the_nearest_passing_reference(self):
        e = GraphEdits()
        left, right = [e.node("bool", value=value) for value in (False, True)]
        function = e.node("function", name="policy", params=[], returns="bool",
                          body=e.node("block", statements=[]), result=e.binary("and", left, right))
        self.seed(e, function, False)
        self.apply(self.replace(right, "bool", value=False))
        self.checkpoint()
        self.apply(*(self.replace(id, "bool", value=True) for id in (left, right)))
        self.checkpoint()
        result = self.refusal("ambiguous_snapshot_repair")
        self.assertEqual([d["node"] for d in result["diagnostics"]], [left, right])

    def ambiguous_scalar(self, e, name):
        parameter = e.node("parameter",name="seed",ty="i32")
        left,right = e.integer(0),e.integer(0)
        weighted = e.binary("add",e.read(parameter),right)
        f = e.function(name,[parameter],e.binary("multiply",left,weighted))
        requirement = e.node("requirement",retained=True,statement="Zero seed must stay zero",
                             targets=[f],inputs=[0],expected_result=0)
        return f,requirement,left,right

    def test_derives_and_keeps_a_discriminating_scalar_example(self):
        e = GraphEdits()
        f,requirement,left,right = self.ambiguous_scalar(e,"adjust")
        e.node("module",name="api",functions=[f],exports=[f])
        e.commit(self.binary,self.graph)
        reference = self.checkpoint()
        self.apply(self.replace(left,"i32",value=1),self.replace(right,"i32",value=1))
        self.checkpoint()
        # Either restoration passes seed zero. Seed one distinguishes them.
        result = self.refusal("ambiguous_snapshot_repair")
        diagnostics = result["diagnostics"]
        self.assertEqual([d["node"] for d in diagnostics],[left,right])
        self.assertEqual([d["recovery_reference"] for d in diagnostics],[reference,reference])
        argument = {"position":0,"value":1}
        revision = self.state()["revision"]
        for diagnostic, expected in zip(diagnostics,(0,1),strict=True):
            self.assertEqual(diagnostic["distinguishing_example"],{
                "function":f,"revision":revision,"from_requirement":requirement,
                "with_argument":argument,"observed":expected,
            })
        example = {"from_requirement":requirement,"with_argument":argument,"expected_result":0,
                   "statement":"The seed does not affect this disabled adjustment"}
        request = {"reference_commit":reference,"example":example}
        self.refusal("missing_recovery_revision", retain_example=request)
        self.refusal("stale_revision", revision=revision-1, retain_example=request)
        for bad_arg in ({"position":1,"value":1},{"position":0,"value":True},{"position":0,"value":0}):
            self.refusal("invalid_derived_repair_argument",revision=revision,
                         retain_example=dict(request,example=dict(example,with_argument=bad_arg)))
        self.refusal("missing_reference_statement",revision=revision,
                     retain_example=dict(request,example=dict(example,statement=" ")))
        response, receipt = self.recover(revision=revision,retain_example=request)
        self.assertFalse(response["isError"],receipt)
        self.assertEqual(receipt["snapshot_repair"]["node"],left)
        new = str(receipt["snapshot_repair"]["retained_example"])
        saved = self.state()["nodes"][new]
        self.assertEqual(saved["inputs"],[1])
        self.assertEqual(saved["expected_result"],0)
        self.assertTrue(saved["retained"])

    def test_preserves_a_decision_that_requires_two_flags_to_change_together(self):
        e = GraphEdits()
        payload = e.node("parameter",name="payload",ty="byte_view")
        modes = [e.node("parameter",name=mode,ty="bool") for mode in ("streaming","allow_partial")]
        left, right = [e.node("bool",value=False) for _ in modes]
        a = e.node("let",name="a",ty="bool",value=left)
        b = e.node("let",name="b",ty="bool",value=right)
        answer = e.node("let",name="answer",ty="bool",value=e.binary("and",e.read(a),e.read(b)))
        joint = e.binary("and", *(e.read(mode) for mode in modes))
        choose = e.node("if",condition=joint,else_block=e.node("block",statements=[]),
                        then_block=e.node("block",statements=[e.node("set",binding=answer,value=e.read(a))]))
        function = e.node("function",name="accept",params=[payload,*modes],returns="bool",
                          body=e.node("block",statements=[a,b,answer,choose]),result=e.read(answer))
        e.node("module",name="decoder",functions=[function],exports=[function])
        data = [0,129,255]
        requirement = e.node("requirement",statement="Ordinary call remains disabled",targets=[function],
                             inputs=[data,False,False],expected_result=False,retained=True)
        e.commit(self.binary,self.graph)
        reference = self.checkpoint()
        self.apply(self.replace(left,"bool",value=True),self.replace(right,"bool",value=True))
        self.checkpoint()
        refusal = self.refusal("ambiguous_snapshot_repair")
        signals = [d["distinguishing_example"] for d in refusal["diagnostics"]]
        revision = self.state()["revision"]
        changes = [dict(position=1,value=True),dict(position=2,value=True)]
        self.assertEqual(signals,[dict(function=function,revision=revision,from_requirement=requirement,
                                      with_arguments=changes,observed=observed) for observed in (False,True)])
        choice = dict(from_requirement=requirement,with_arguments=changes,expected_result=False,
                      statement="The joint streaming mode must remain disabled")
        request = dict(reference_commit=reference,example=choice)
        self.refusal("missing_recovery_revision",retain_example=request)
        for extra in (dict(with_arguments=[changes[0]]*2),dict(with_argument=changes[0]),
                      dict(with_arguments=[dict(position=0,value=True),changes[1]])):
            self.refusal("invalid_derived_repair_argument",revision=revision,
                         retain_example=dict(request,example={**choice,**extra}))
        broken = self.graph.read_bytes()
        for decision in (dict(retain_example=request), dict(preserve_reference="Keep the previous decoder behavior")):
            self.graph.write_bytes(broken)
            response, receipt = self.recover(revision=revision, **decision)
            self.assertFalse(response["isError"],receipt)
            self.assertEqual(receipt["snapshot_repair"]["node"],left)
            saved = self.state()["nodes"][str(receipt["snapshot_repair"]["retained_example"])]
            self.assertEqual((saved["inputs"],saved["expected_result"],saved["retained"]),([data,True,True],False,True))

    def test_returns_independent_questions_together_and_keeps_all_answers_atomically(self):
        e = GraphEdits()
        parts = [self.ambiguous_scalar(e,f"adjust_{ix}") for ix in range(4)]
        exports = [function for function,_,_,_ in parts]
        e.node("module",name="api",functions=exports,exports=exports)
        e.commit(self.binary,self.graph)
        reference = self.checkpoint()
        self.apply(*(self.replace(node,"i32",value=1) for _,_,left,right in parts for node in (left,right)))
        self.checkpoint()
        result = self.refusal("ambiguous_snapshot_repair")
        revision = self.state()["revision"]
        choices = []
        for i,(function,requirement,left,right) in enumerate(parts):
            group = result["diagnostics"][2*i:2*i+2]
            self.assertEqual([d["node"] for d in group],[left,right])
            self.assertEqual([d["repair_group"] for d in group],[left,left])
            self.assertEqual([d["recovery_reference"] for d in group],[reference,reference])
            observed = [d["distinguishing_example"] for d in group]
            self.assertEqual([item["function"] for item in observed],[function,function])
            self.assertEqual([item["observed"] for item in observed],[0,1])
            choices.append(dict(from_requirement=requirement,with_argument=observed[0]["with_argument"],
                                expected_result=0,statement="Disable the adjustment at seed one"))
        request = dict(reference_commit=reference,examples=choices)
        self.refusal("invalid_recovery_examples",revision=revision,retain_example=dict(request,example=choices[0]))
        self.refusal("invalid_recovery_examples",revision=revision,retain_example=dict(request,examples=choices+[choices[0]]))
        self.refusal("missing_recovery_revision",retain_example=request)
        refusal = self.refusal("ambiguous_snapshot_repair",revision=revision,
                              retain_example=dict(request,examples=choices[:2]))
        self.assertEqual([d["repair_group"] for d in refusal["diagnostics"]],
                         [left for _,_,left,_ in parts[2:] for _ in range(2)])
        self.assertTrue(all(d["recovery_reference"]==reference for d in refusal["diagnostics"]))
        future = self.state()["next_id"]
        self.refusal("invalid_reference_example",revision=revision,
                     retain_example=dict(request,examples=[choices[0],dict(choices[1],from_requirement=future)]))
        response, receipt = self.recover(revision=revision,retain_example=request)
        self.assertFalse(response["isError"],receipt)
        self.assertEqual(receipt["snapshot_repair"]["nodes"],[left for _,_,left,_ in parts])
        self.assertEqual(receipt["snapshot_repair"]["native_trials"],8)
        required = receipt["snapshot_repair"]["retained_examples"]
        self.assertNotIn("retained_example",receipt["snapshot_repair"])
        self.assertEqual(len(receipt["verified_requirements"]),8)
        self.assertEqual([self.state()["nodes"][str(id)]["inputs"] for id in required],[[1]]*4)

    def test_preserving_the_reference_derives_results_for_all_groups(self):
        e = GraphEdits()
        parts = [self.ambiguous_scalar(e,f"preserve_{i}") for i in range(2)]
        functions = [part[0] for part in parts]
        e.node("module",name="api",functions=functions,exports=functions)
        e.commit(self.binary,self.graph)
        reference = self.checkpoint()
        self.apply(*(self.replace(node,"i32",value=1) for _,_,left,right in parts for node in (left,right)))
        self.checkpoint()
        revision = self.state()["revision"]
        policy = "The disabled adjustments preserve the historical return values"
        self.refusal("invalid_recovery_policy",preserve_reference=" ")
        self.refusal("invalid_recovery_policy",preserve_reference=policy,retain_example={
            "reference_commit":reference,"example":{"from_requirement":parts[0][1]},
        })
        self.refusal("stale_revision",revision=revision-1,preserve_reference=policy)
        reply, result = self.recover(revision=revision,preserve_reference=policy)
        self.assertFalse(reply["isError"],result)
        self.assertEqual(result["reference_commit"],reference)
        self.assertEqual(result["example_expectation_source"],"reference")
        repair = result["snapshot_repair"]
        self.assertEqual(repair["nodes"],[part[2] for part in parts])
        for id, function in zip(repair["retained_examples"],functions,strict=True):
            saved = self.state()["nodes"][str(id)]
            self.assertEqual(saved["inputs"],[1])
            self.assertEqual(saved["targets"],[function])
            self.assertEqual(saved["expected_result"],0)
            self.assertEqual(saved["statement"],policy)

    def test_preservation_refuses_when_neither_candidate_matches(self):
        e = GraphEdits()
        argument = e.node("parameter",name="seed",ty="i32")
        left,right = e.integer(0),e.integer(0)
        a = e.node("let",name="a",ty="i32",value=left)
        b = e.node("let",name="b",ty="i32",value=right)
        offset = e.node("let",name="offset",ty="i32",value=e.binary("multiply",e.read(a),e.read(b)))
        choose = e.binary("equal",e.read(argument),e.integer(1))
        adjusted = e.binary("add",e.read(a),e.binary("multiply",e.integer(2),e.read(b)))
        yes = e.node("block",statements=[e.node("set",binding=offset,value=adjusted)])
        plan = e.node("if",condition=choose,then_block=yes,else_block=e.node("block",statements=[]))
        f = e.node("function",name="tune",params=[argument],returns="i32",
                   body=e.node("block",statements=[a,b,offset,plan]),result=e.read(offset))
        e.node("module",name="api",functions=[f],exports=[f])
        e.node("requirement",retained=True,statement="The zero seed has no adjustment",
               targets=[f],inputs=[0],expected_result=0)
        e.commit(self.binary,self.graph)
        self.checkpoint()
        self.apply(self.replace(left,"i32",value=1),self.replace(right,"i32",value=1))
        self.checkpoint()
        refusal = self.refusal("reference_repair_unavailable",preserve_reference="Preserve the old adjustment")
        self.assertEqual([d["distinguishing_example"]["observed"] for d in refusal["diagnostics"][:2]],[2,1])
        self.assertIn("neither candidate",refusal["diagnostics"][-1]["message"])

    def boolean_tuple_history(self, *, completes=True):
        e = GraphEdits()
        param = e.node("parameter",name="mode",ty="bool")
        left,right = [e.node("bool",value=False) for _ in range(2)]
        a = e.node("let",name="a",ty="bool",value=left)
        b = e.node("let",name="b",ty="bool",value=right)
        answer = e.node("let",name="answer",ty="bool",value=e.binary("and",e.read(a),e.read(b)))
        yes = e.node("block",statements=[e.node("set",binding=answer,value=e.read(a))])
        switch = e.node("if",condition=e.read(param),then_block=yes,else_block=e.node("block",statements=[]))
        statements = [a, b, answer, switch]
        if not completes:
            # Only the historical graph hangs, and only for the new probe input.
            any_enabled = e.binary("or", e.read(a), e.read(b))
            should_hang = e.node("if_value", returns="bool", condition=any_enabled,
                                 when_true=e.node("bool", value=False), when_false=e.read(param))
            statements.append(e.node("while", condition=should_hang,
                                     body=e.node("block", statements=[])))
        f = e.node("function",name="allow",params=[param],returns="bool",
                   body=e.node("block",statements=statements),result=e.read(answer))
        e.node("module",name="api",functions=[f],exports=[f])
        e.node("requirement",retained=True,statement="Ordinary mode is disabled",targets=[f],
               inputs=[False],expected_result=False)
        e.commit(self.binary,self.graph)
        self.checkpoint()
        self.apply(self.replace(left,"bool",value=True),self.replace(right,"bool",value=True))
        self.checkpoint()
        return f, left

    def test_preservation_can_use_a_generated_boolean_tuple(self):
        _, left = self.boolean_tuple_history()
        reply, receipt = self.recover(preserve_reference="Both modes should keep the previous behavior")
        self.assertFalse(reply["isError"],receipt)
        self.assertEqual(receipt["snapshot_repair"]["node"],left)
        id = str(receipt["snapshot_repair"]["retained_example"])
        self.assertEqual(self.state()["nodes"][id]["inputs"],[True])
        self.assertEqual(self.state()["nodes"][id]["expected_result"],False)

    def test_preservation_reports_a_timed_out_reference(self):
        function, _ = self.boolean_tuple_history(completes=False)
        receipt = self.refusal("reference_repair_unavailable",
                               preserve_reference="Both modes should keep the previous behavior")
        reference = next(d for d in receipt["diagnostics"] if d["code"] == "reference_repair_unavailable")
        observation = reference["function_result"]
        self.assertEqual(observation["function"], function)
        self.assertEqual(observation["execution"], {"status": "timed_out"})
        self.assertIsNone(observation["actual"])

    def test_reference_choice_keeps_a_later_explicit_requirement(self):
        e = GraphEdits()
        function, _, left, right = self.ambiguous_scalar(e,"explicit_update")
        e.node("module",name="api",functions=[function],exports=[function])
        e.commit(self.binary,self.graph)
        self.checkpoint()
        requirement = dict(kind="requirement",targets=[function],retained=True,inputs=[1],
                           expected_result=1,exit_code=None,statement="The new release intentionally adjusts seed one")
        next_id = str(self.state()["next_id"])
        self.apply(self.replace(left,"i32",value=1),self.replace(right,"i32",value=1),
                   dict(op="insert",node=requirement))
        self.checkpoint()
        policy = "Preserve historical values where the retained examples leave a choice"
        reply, receipt = self.recover(preserve_reference=policy)
        self.assertFalse(reply["isError"],receipt)
        self.assertEqual(receipt["snapshot_repair"]["node"],right)
        self.assertNotIn("example_expectation_source",receipt)
        self.assertEqual(self.state()["nodes"][next_id],requirement)

    def test_stored_reference_policy_leaves_only_the_uncovered_choice(self):
        e = GraphEdits()
        covered,uncovered = [self.ambiguous_scalar(e,name) for name in ("covered","uncovered")]
        exports = [covered[0],uncovered[0]]
        private = e.function("private",[],e.integer(7))
        e.node("module",name="api",functions=[*exports,private],exports=exports)
        e.commit(self.binary,self.graph)
        policy = dict(kind="requirement",retained=True,preserve_reference=True,targets=[covered[0]],
                      statement="The covered function keeps the old behavior where examples conflict")
        policy_id = self.state()["next_id"]
        self.apply(dict(op="insert",node=policy))
        reference = self.checkpoint()
        baseline = self.state()
        for invalid,code in (
            (policy,"duplicate_reference_policy"),
            (dict(policy,retained=False,targets=[uncovered[0]]),"invalid_reference_policy"),
            (dict(policy,targets=[private]),"invalid_reference_policy"),
            (dict(policy,targets=[uncovered[2]]),"invalid_reference_policy"),
        ):
            reply, result = call(self.binary,self.graph,"apply",dict(revision=baseline["revision"],
                edits=[dict(op="insert",node=invalid)]))
            self.assertTrue(reply["isError"],result)
            self.assertEqual(result["diagnostics"][0]["code"],code)
            self.assertEqual(self.state(),baseline)
        self.apply(*(self.replace(node,"i32",value=1) for node in (*covered[2:],*uncovered[2:])))
        self.checkpoint()
        result = self.refusal("ambiguous_snapshot_repair")
        self.assertEqual([d["node"] for d in result["diagnostics"]],list(uncovered[2:]))
        choice = dict(from_requirement=uncovered[1],with_argument={"position":0,"value":1},
                      expected_result=1,statement="The new release deliberately adjusts seed one here")
        reply, receipt = self.recover(revision=self.state()["revision"],retain_example={
            "reference_commit":reference,"example":choice,
        })
        self.assertFalse(reply["isError"],receipt)
        self.assertEqual(receipt["reference_policies"],[policy_id])
        self.assertEqual(receipt["example_expectation_source"],"reference")
        self.assertEqual(receipt["snapshot_repair"]["nodes"],[covered[2],uncovered[3]])
        graph = self.state()
        examples = [graph["nodes"][str(id)] for id in receipt["snapshot_repair"]["retained_examples"]]
        expected = {r["targets"][0]:(r["expected_result"],r["statement"]) for r in examples}
        self.assertEqual(expected,{covered[0]:(0,policy["statement"]),uncovered[0]:(1,choice["statement"])})
        self.assertEqual(graph["nodes"][str(policy_id)],baseline["nodes"][str(policy_id)])

    def test_stored_reference_policy_works_after_reopening(self):
        e = GraphEdits()
        function,_,left,right = self.ambiguous_scalar(e,"normal")
        e.node("module",name="api",functions=[function],exports=[function])
        policy = e.node("requirement",retained=True,preserve_reference=True,targets=[function],
                        statement="Keep the published return values")
        e.commit(self.binary,self.graph)
        reference = self.checkpoint()
        self.apply(self.replace(left,"i32",value=1),self.replace(right,"i32",value=1))
        self.checkpoint()
        reply, before = call(self.binary,self.graph,"verify",{})
        self.assertFalse(reply["isError"],before)
        self.assertEqual(before["structural"],[policy])
        reply, receipt = self.recover()
        self.assertFalse(reply["isError"],receipt)
        self.assertEqual(receipt["reference_commit"],reference)
        self.assertEqual(receipt["reference_policies"],[policy])
        self.assertEqual(receipt["snapshot_repair"]["node"],left)

    def test_recovery_intersects_executed_nodes_for_each_failed_example(self):
        e = GraphEdits()
        param = e.node("parameter",name="side",ty="bool")
        common = e.integer(0)
        left, right = [[e.integer(0) for _ in range(6)] for _ in range(2)]
        result = e.node("let",name="result",ty="i32",value=e.integer(0))

        def block(nodes):
            value,*remaining = nodes
            for node in remaining:
                value = e.binary("add",value,node)
            return e.node("block",statements=[e.node("set",binding=result,value=value)])

        condition = e.node("if",condition=e.read(param),then_block=block(left),else_block=block(right))
        f = e.node("function",name="select",params=[param],returns="i32",
                   body=e.node("block",statements=[result,condition]),result=e.binary("add",e.read(result),common))
        e.node("module",name="api",functions=[f],exports=[f])
        for value in (False,True):
            e.node("requirement",retained=True,statement="Keep the previous sum on this branch",targets=[f],
                   inputs=[value],expected_result=0)
        e.commit(self.binary,self.graph)
        self.checkpoint()
        inactive = [self.replace(node,"i32",value=1 if index%2==0 else -1)
                    for index,node in enumerate(left+right)]
        self.apply(self.replace(common,"i32",value=1),*inactive)
        self.checkpoint()
        fault = self.state()
        reply,receipt = self.recover()
        self.assertFalse(reply["isError"],receipt)
        self.assertEqual(receipt["snapshot_repair"]["node"],common)
        self.assertEqual(receipt["snapshot_repair"]["coverage"],{"cases":2,"excluded":12})
        self.assertEqual(receipt["snapshot_repair"]["native_trials"],1)
        restored = self.state()
        self.assertEqual([id for id,node in fault["nodes"].items() if restored["nodes"][id]!=node],[str(common)])

    def test_inactive_candidates_are_excluded_only_from_single_edits(self):
        e = GraphEdits()
        flags = [e.integer(0) for _ in range(10)]
        target = e.integer(1)
        result = e.node("let",name="result",ty="i32",value=e.integer(0))
        chosen = target
        for node in flags:
            chosen = e.binary("add",chosen,node)
        yes = e.node("block",statements=[e.node("set",binding=result,value=chosen)])
        fallback = e.integer(7)
        no = e.node("block",statements=[e.node("set",binding=result,value=fallback)])
        condition = e.node("bool",value=True)
        choice = e.node("if",condition=condition,then_block=yes,else_block=no)
        f = e.node("function",name="choose",params=[],returns="i32",
                   body=e.node("block",statements=[result,choice]),result=e.read(result))
        self.seed(e,f,1)
        self.apply(self.replace(condition,"bool",value=False),self.replace(target,"i32",value=2),
                   self.replace(fallback,"i32",value=8),
                   *(self.replace(node,"i32",value=1 if index%2==0 else -1) for index,node in enumerate(flags)))
        self.checkpoint()
        # This pair works, but its second member was not executed in the failed run.
        self.refusal("no_snapshot_repair")
        self.apply(self.replace(condition,"bool",value=True),self.replace(target,"i32",value=1))
        reply,result = call(self.binary,self.graph,"verify",{})
        self.assertFalse(reply["isError"],result)
        self.assertTrue(result["function_checks"][0]["passed"])

    def test_coverage_uses_the_high_bit_of_the_candidate_mask(self):
        e = GraphEdits()
        dormant = [e.integer(0) for _ in range(63)]
        output = e.node("let",name="result",ty="i32",value=e.integer(0))
        active = e.integer(0)
        value,*rest = dormant
        for id in rest:
            value = e.binary("add",value,id)
        choose = e.node("if",condition=e.node("bool",value=True),
                        then_block=e.node("block",statements=[e.node("set",binding=output,value=active)]),
                        else_block=e.node("block",statements=[e.node("set",binding=output,value=value)]))
        f = e.node("function",name="bound",params=[],returns="i32",
                   body=e.node("block",statements=[output,choose]),result=e.read(output))
        self.seed(e,f,0)
        self.apply(*(self.replace(id,"i32",value=1) for id in (*dormant,active)))
        self.checkpoint()
        reply,receipt = self.recover()
        self.assertFalse(reply["isError"],receipt)
        self.assertEqual(receipt["snapshot_repair"]["node"],active)
        self.assertEqual(receipt["snapshot_repair"]["coverage"],{"cases":1,"excluded":63})

    def large_independent_branches(self, coupled=False):
        e = GraphEdits()
        parts = []
        for i in range(2):
            arg = e.node("parameter",name="late",ty="bool")
            active = e.integer(0)
            dormant = [e.integer(0) for _ in range(7)]
            late,*rest = dormant
            for id in rest:
                late = e.binary("add",late,id)
            output = e.node("let",name="output",ty="i32",value=e.integer(0))
            yes = e.node("block",statements=[e.node("set",binding=output,value=late)])
            no = e.node("block",statements=[e.node("set",binding=output,value=active)])
            selection = e.node("if",condition=e.read(arg),then_block=yes,else_block=no)
            f = e.node("function",name=f"branch_{i}",params=[arg],returns="i32",
                       body=e.node("block",statements=[output,selection]),result=e.read(output))
            e.node("requirement",retained=True,statement="The earlier branch stays zero",targets=[f],
                   inputs=[False],expected_result=0)
            parts.append((f,active,dormant))
        exports = [function for function,_,_ in parts]
        if coupled:
            calls = [e.node("call",function=f,args=[e.node("bool",value=True)]) for f in exports]
            aggregate = e.function("aggregate",[],e.binary("add",*calls))
            exports.append(aggregate)
        e.node("module",name="api",functions=exports,exports=exports)
        e.commit(self.binary,self.graph)
        self.checkpoint()
        edits = [self.replace(id,"i32",value=1) for _,active,dormant in parts for id in (active,*dormant)]
        targets = [(f,[True],7) for f,_,_ in parts]
        if coupled:
            targets.append((aggregate,[],14))
        edits.extend(dict(op="insert",node=dict(kind="requirement",retained=True,statement="New behavior",
                                                targets=[target],inputs=inputs,expected_result=expected))
                     for target,inputs,expected in targets)
        self.apply(*edits)
        self.checkpoint()
        return [active for _,active,_ in parts]

    def test_coverage_scales_across_independent_regressions(self):
        expected = self.large_independent_branches()
        reply, receipt = self.recover()
        self.assertFalse(reply["isError"],receipt)
        repair = receipt["snapshot_repair"]
        self.assertEqual(repair["nodes"],expected)
        self.assertEqual(repair["coverage"],{"cases":2,"excluded":14})
        self.assertEqual(repair["candidates"],2)
        self.assertEqual(repair["native_trials"],2)
        self.assertEqual(len(receipt["verified_requirements"]),4)

    def test_coverage_keeps_a_passing_callers_dependency_scope(self):
        self.large_independent_branches(coupled=True)
        self.refusal("repair_search_limit")

    def test_verified_edit_repairs_from_the_committed_graph_without_a_git_commit(self):
        e = GraphEdits()
        returning = e.integer(7)
        f = e.function("stable",[],returning)
        e.node("module",name="api",functions=[f],exports=[f])
        retained = e.node("requirement",retained=True,statement="Published result stays seven",
                          targets=[f],expected_result=7)
        e.commit(self.binary,self.graph)
        baseline = self.graph.read_bytes()
        note = dict(kind="requirement",statement="Keep this release note",targets=[f],exit_code=None)
        edits = [self.replace(returning,"i32",value=8),dict(op="insert",node=note)]
        request = dict(revision=1,verify=True,edits=edits)
        reply, result = call(self.binary,self.graph,"apply",request)
        self.assertTrue(reply["isError"],result)
        self.assertEqual(result["diagnostics"][0]["code"],"function_example_failed")
        self.assertEqual(self.graph.read_bytes(),baseline)
        reply, result = call(self.binary,self.graph,"apply",dict(request,repair_from_base=True))
        self.assertFalse(reply["isError"],result)
        self.assertEqual(result["revision"],2)
        self.assertEqual(result["verified_requirements"],[retained])
        self.assertEqual(result["snapshot_repair"]["node"],returning)
        self.assertEqual(result["snapshot_repair"]["reference_revision"],1)
        state = self.state()
        self.assertEqual(state["nodes"][str(returning)]["value"],7)
        self.assertEqual(state["nodes"][str(result["inserted"][0]["id"])],note)

    def test_edit_repair_refuses_to_guess_a_new_expectation(self):
        e = GraphEdits()
        returning = e.integer(7)
        f = e.function("stable",[],returning)
        self.seed(e,f,7)
        expectation = dict(kind="requirement",retained=True,statement="Requires a different value",
                           targets=[f],expected_result=9)
        before = self.graph.read_bytes()
        edits = [self.replace(returning,"i32",value=8),dict(op="insert",node=expectation)]
        reply, result = call(self.binary,self.graph,"apply",dict(revision=1,verify=True,
                             repair_from_base=True,edits=edits))
        self.assertTrue(reply["isError"],result)
        self.assertIn("changed_base_repair_contract",[item["code"] for item in result["diagnostics"]])
        self.assertEqual(self.graph.read_bytes(),before)

    def test_repair_policy_survives_an_earlier_type_error_in_a_held_draft(self):
        e = GraphEdits()
        existing, intentional = e.integer(7), e.integer(2)
        f,g = e.function("stable",[],existing),e.function("new_number",[],intentional)
        e.node("module",name="api",functions=[f,g],exports=[f,g])
        e.node("requirement",retained=True,statement="Published result stays seven",targets=[f],expected_result=7)
        e.commit(self.binary,self.graph)
        edits = [self.replace(existing,"i32",value=8),self.replace(intentional,"bool",value=True)]
        fix = self.replace(intentional,"i32",value=9)
        request = ("apply",dict(revision=1,draft="keep",verify=True,repair_from_base=True,edits=edits))
        resume = ("apply",dict(revision=1,draft="resume",edits=[fix]))
        _,events,results = exchange(self.binary,self.graph,[request,resume])
        self.assertEqual([event["result"]["isError"] for event in events],[True,False])
        self.assertEqual(results[0]["diagnostics"][0]["code"],"type_mismatch")
        self.assertEqual(results[0]["diagnostics"][0]["draft"]["revision"],1)
        self.assertEqual(results[1]["snapshot_repair"]["node"],existing)
        state = self.state()
        self.assertEqual(state["nodes"][str(existing)]["value"],7)
        self.assertEqual(state["nodes"][str(intentional)]["value"],9)

    def test_native_failure_summary_preserves_held_draft_and_repair_diagnostics(self):
        e = GraphEdits()
        old = e.integer(7)
        f = e.function("stable", [], old)
        g = e.function("another", [], e.integer(9))
        e.node("module", name="api", functions=[f, g], exports=[f, g])
        for index in range(6):
            e.node("requirement", retained=True, statement=f"Stable result {index}",
                   targets=[f], expected_result=7)
        e.commit(self.binary, self.graph)
        later_example = dict(kind="requirement", retained=True, statement="An unsatisfied new condition",
                             targets=[g], expected_result=10)
        next_id = self.state()["next_id"]
        edits = [self.replace(old, "i32", value=8), dict(op="insert", node=later_example)]
        apply = dict(revision=1, draft="keep", verify=True, repair_from_base=True,
                     diagnostics="summary", edits=edits)
        resume = dict(revision=1, draft="resume", receipt="summary", edits=[
            self.replace(old, "i32", value=7),
            dict(op="set_requirement_retained", id=next_id, retained=False),
            dict(op="replace", id=next_id, node=dict(later_example, expected_result=9)),
        ])
        _, events, results = exchange(self.binary, self.graph, [("apply", apply), ("apply", resume)])
        self.assertEqual([event["result"]["isError"] for event in events], [True, False], results)
        failure = results[0]["diagnostics"]
        self.assertEqual(failure[0]["draft"]["applied_edits"], 2)
        self.assertEqual(failure[0]["draft"]["next_id"], next_id + 1)
        summary = failure[0]["native_failure_summary"]
        self.assertEqual(summary["total_examples"], 7)
        self.assertEqual(summary["shown_examples"], 4)
        self.assertEqual([(group["function"], group["count"]) for group in summary["groups"]], [(f, 6), (g, 1)])
        self.assertIn("changed_base_repair_contract", [entry["code"] for entry in failure])
        self.assertIn(next_id, [entry.get("node") for entry in failure])
        self.assertEqual(results[1]["revision"], 2)
        self.assertEqual(results[1]["verified_requirements_count"], 7)
        self.assertNotIn("verified_requirements", results[1])

    def test_repair_of_native_contract_preserves_the_commit_call_policy(self):
        e = GraphEdits()
        parameter = e.node("parameter",name="requested",ty="i32")
        returning,argument = e.integer(7),e.integer(3)
        target = e.function("result",[parameter],returning)
        caller = e.function("caller",[],e.node("call",function=target,args=[argument]))
        e.node("module",name="api",functions=[target,caller],exports=[target,caller])
        e.node("requirement",retained=True,statement="Keep the published result",targets=[target],
               inputs=[3],expected_result=7)
        e.commit(self.binary,self.graph)
        saved = self.graph.read_bytes()
        request = dict(
            revision=1, verify=True, repair_from_base=True,
            call_policy=dict(function=target, argument=0, value=3),
            edits=[self.replace(returning, "i32", value=8), self.replace(argument, "i32", value=4)],
        )
        reply, failure = call(self.binary, self.graph, "apply", request)
        self.assertTrue(reply["isError"], failure)
        self.assertEqual(failure["diagnostics"][0]["code"], "call_policy_failed")
        self.assertEqual(self.graph.read_bytes(), saved)

        note = dict(kind="requirement", statement="Record the migration", targets=[caller])
        resume = dict(revision=1, draft="resume", edits=[
            self.replace(argument, "i32", value=3),
            dict(op="insert", node=note),
        ])
        _, events, results = exchange(self.binary, self.graph, [
            ("apply", dict(request, draft="keep")), ("apply", resume),
        ])
        self.assertEqual([event["result"]["isError"] for event in events], [True, False], results)
        blocked, resumed = results
        self.assertEqual(blocked["diagnostics"][0]["code"], "call_policy_failed")
        self.assertEqual(blocked["diagnostics"][0]["draft"]["applied_edits"], 2)
        self.assertEqual(resumed["revision"], 2)
        self.assertEqual(resumed["snapshot_repair"]["node"], returning)
        state = self.state()["nodes"]
        self.assertEqual(state[str(returning)]["value"], 7)
        self.assertEqual(state[str(argument)]["value"], 3)
        self.assertEqual(state[str(resumed["inserted"][0]["id"])]["statement"], note["statement"])

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
    def test_approved_proof_resolves_ambiguous_native_edit_repairs(self):
        for scenario in ("single", "pair", "history"):
            with self.subTest(scenario=scenario):
                shift = scenario == "pair"
                project = self.graph.with_name(f"repair-{scenario}.spg.json")
                edits = GraphEdits()
                scale = edits.integer(0)
                offset = edits.integer(0)
                argument, = edits.parameters(["value"])
                shifted = edits.binary("add", offset, edits.read(argument))
                result = edits.binary("multiply", scale, shifted)
                changes = [self.replace(node, "i32", value=1) for node in (scale, offset)]
                expected_restoration = {"node": scale}
                if shift:
                    summand = edits.integer(0)
                    result = edits.binary("add", result, summand)
                    changes.append(self.replace(summand, "i32", value=2))
                    expected_restoration = {"nodes": [scale, summand]}
                entry = edits.function("compute", [argument], result)
                edits.node("module", name="api", functions=[entry], exports=[entry])
                example = edits.node("requirement", retained=True, statement="Keep the result at zero",
                                     targets=[entry], inputs=[0], expected_result=0)
                edits.commit(self.binary, project)
                approved = self.checkpoint(project)
                proof = dict(kind="requirement", retained=True, targets=[entry],
                             statement="Keep the result on every input", preserve_result_from=approved)
                response, body = call(self.binary, project, "apply", dict(
                    revision=1, verify=True, edits=[dict(op="insert", node=proof)]))
                self.assertFalse(response["isError"], body)
                [requirement] = body["verified_result_equivalence"]

                if scenario == "history":
                    self.checkpoint(project)
                    response, body = call(self.binary, project, "apply", dict(revision=2, edits=changes))
                    self.assertFalse(response["isError"], body)
                    self.checkpoint(project)
                    tool, request, expected_revision = "recover", {"revision": 3}, 4
                else:
                    tool = "apply"
                    request = dict(revision=2, verify=True, repair_from_base=True, edits=changes)
                    expected_revision = 3

                saved = project.read_bytes()
                with patch.dict(os.environ, MIZUME_Z3=str((self.repo / "missing-z3").resolve())):
                    response, body = call(self.binary, project, tool, request)
                self.assertTrue(response["isError"], body)
                self.assertIn("result_equivalence_unresolved", [d["code"] for d in body["diagnostics"]])
                self.assertEqual(project.read_bytes(), saved)

                response, body = call(self.binary, project, tool, request)
                self.assertFalse(response["isError"], body)
                for key, value in expected_restoration.items():
                    self.assertEqual(body["snapshot_repair"][key], value)
                self.assertEqual(body["verified_requirements"], [example])
                self.assertEqual(body["verified_result_equivalence"], [requirement])
                state = json.loads(project.read_bytes())
                self.assertEqual(state["revision"], expected_revision)
                self.assertEqual(state["nodes"][str(scale)]["value"], 0)
                self.assertEqual(state["nodes"][str(offset)]["value"], 1)
                if shift:
                    self.assertEqual(state["nodes"][str(summand)]["value"], 0)

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
    def test_approved_proofs_resolve_independent_repairs(self):
        scenarios = (("apply", "module"), ("recover", "joint"), ("recover", "partial"),
                     ("recover", "coupled"), ("recover", "coupled_explicit"), ("recover", "observable"))
        for stage, scope in scenarios:
            with self.subTest(stage=stage, scope=scope):
                project = self.graph.with_name(f"independent-{scope}.spg.json")
                edits = GraphEdits()
                functions, scales, offsets, examples = [], [], [], []
                for name in ("read", "write"):
                    arg, = edits.parameters(["value"])
                    scale, offset = edits.integer(0), edits.integer(0)
                    if scope == "observable" and name == "read":
                        # The scalar probes 1, -1 and MIN are all uninformative
                        # for this group. The proof couples it to write(1).
                        marker = edits.node("let", name="marker", ty="i32", value=edits.integer(0))
                        equal = edits.binary("equal", edits.read(arg), edits.integer(42))
                        mark = edits.node("set", binding=marker, value=edits.integer(1))
                        branch = edits.node("if", condition=equal,
                                            then_block=edits.node("block", statements=[mark]),
                                            else_block=edits.node("block", statements=[]))
                        shifted = edits.binary("add", offset, edits.read(marker))
                        result = edits.binary("multiply", scale, shifted)
                        function = edits.node("function", name=name, params=[arg], returns="i32",
                                              body=edits.node("block", statements=[marker, branch]), result=result)
                    else:
                        shifted = edits.binary("add", offset, edits.read(arg))
                        result = edits.binary("multiply", scale, shifted)
                        function = edits.function(name, [arg], result)
                    functions.append(function)
                    scales.append(scale)
                    offsets.append(offset)
                    examples.append(edits.node("requirement", retained=True,
                                               statement=f"Keep {name} at zero on this input",
                                               targets=[function], inputs=[0], expected_result=0))
                target = functions[0]
                if scope in ("joint", "coupled", "coupled_explicit", "observable"):
                    value, = edits.parameters(["value"])
                    arguments = ([edits.integer(42), edits.integer(1)] if scope == "observable"
                                 else [edits.read(value), edits.read(value)])
                    a, b = [edits.node("call", function=fn, args=[arg])
                            for fn, arg in zip(functions, arguments, strict=True)]
                    if scope == "joint":
                        result = edits.binary("add", edits.binary("multiply", edits.integer(2), a), b)
                    else:
                        result = edits.binary("subtract", a, b)
                    target = edits.function("combined", [value], result)
                    functions.append(target)
                module = edits.node("module", name="api", functions=functions, exports=functions)
                edits.commit(self.binary, project)
                approved = self.checkpoint(project)
                proof = dict(kind="requirement", retained=True, targets=[module if scope == "module" else target],
                             statement="Keep the approved results on every input", preserve_result_from=approved)
                response, body = call(self.binary, project, "apply", dict(
                    revision=1, verify=True, edits=[dict(op="insert", node=proof)]))
                self.assertFalse(response["isError"], body)
                [requirement] = body["verified_result_equivalence"]

                changes = [self.replace(node, "i32", value=1) for node in (*scales, *offsets)]
                if stage == "recover":
                    self.checkpoint(project)
                    response, body = call(self.binary, project, "apply", dict(revision=2, edits=changes))
                    self.assertFalse(response["isError"], body)
                    self.checkpoint(project)
                    request = {"revision": 3}
                    if scope == "coupled_explicit":
                        request["preserve_reference"] = "Keep the approved result of each public function"
                else:
                    request = dict(revision=2, verify=True, repair_from_base=True, edits=changes)

                saved = project.read_bytes()
                response, body = call(self.binary, project, stage, request)
                if scope in ("partial", "coupled", "observable"):
                    self.assertTrue(response["isError"], body)
                    questions = [d for d in body["diagnostics"] if d["code"] == "ambiguous_snapshot_repair"]
                    self.assertEqual(len(questions), 2)
                    [index] = [i for i, scale in enumerate(scales) if scale == questions[0]["node"]]
                    if scope in ("partial", "observable"):
                        self.assertEqual(index, 1)
                    self.assertEqual(questions[1]["node"], offsets[index])
                    self.assertEqual(project.read_bytes(), saved)
                    choice = questions[1]
                    self.assertEqual(choice["distinguishing_example"]["observed"], 1)
                    response, body = call(self.binary, project, "recover", dict(
                        revision=3, retain_example=dict(
                            reference_commit=choice["recovery_reference"],
                            example=dict(from_requirement=examples[index], expected_result=1,
                                         with_argument=choice["distinguishing_example"]["with_argument"],
                                         statement="Allow this public result to change here"),
                        )))
                    self.assertFalse(response["isError"], body)
                    restored = [scales[0], offsets[1]] if scope == "partial" else offsets
                    examples.append(body["snapshot_repair"]["retained_example"])
                else:
                    self.assertFalse(response["isError"], body)
                    restored = scales
                    if scope == "coupled_explicit":
                        added = body["snapshot_repair"]["retained_examples"]
                        self.assertEqual(len(added), 2)
                        examples.extend(added)
                self.assertEqual(body["snapshot_repair"]["nodes"], restored)
                self.assertEqual(body["verified_requirements"], examples)
                self.assertEqual(body["verified_result_equivalence"], [requirement])
                state = json.loads(project.read_bytes())
                for scale, offset in zip(scales, offsets):
                    self.assertEqual(state["nodes"][str(scale)]["value"], int(scale not in restored))
                    self.assertEqual(state["nodes"][str(offset)]["value"], int(offset not in restored))

    def test_does_not_restore_across_changed_or_unretained_contracts(self):
        e = GraphEdits()
        value = e.integer(5)
        function = e.function("example", [], value)
        self.seed(e, function, 5)
        self.apply(
            {"op":"set_requirement_retained", "id":self.requirement,"retained":False},
            self.replace(self.requirement, "requirement", statement="new intention", retained=True,
                         targets=[function], inputs=[], expected_result=6),
        )
        self.checkpoint()
        self.refusal("changed_recovery_contract")
        self.apply({"op":"set_requirement_retained", "id":self.requirement,"retained":False})
        self.checkpoint()
        self.refusal("unretained_recovery_example")

    def test_does_not_cross_a_deleted_snapshot(self):
        e = GraphEdits()
        value = e.integer(5)
        function = e.function("example", [], value)
        self.seed(e, function, 5)
        snapshot = self.graph.read_bytes()
        self.graph.unlink()
        self.checkpoint()
        self.graph.write_bytes(snapshot)
        self.apply(self.replace(value, "i32", value=6))
        self.checkpoint()
        self.refusal("history_snapshot_unavailable")

    def test_rejects_reusing_a_retired_id(self):
        e = GraphEdits()
        value = e.integer(5)
        function = e.function("example", [], value)
        self.seed(e, function, 5)
        retired = self.state()["next_id"]
        note = {"kind":"requirement","statement":"later deleted", "targets":[function]}
        self.apply({"op":"insert","node":note})
        self.apply({"op":"remove","id":retired})
        self.checkpoint()
        self.apply(self.replace(value, "i32", value=6))
        fault = self.state()
        fault["nodes"][str(retired)] = note
        self.graph.write_text(json.dumps(fault))
        self.checkpoint()
        self.refusal("invalid_repair_lineage")

    def test_recovery_crosses_shared_and_inline_snapshot_formats(self):
        e = GraphEdits()
        buffer = e.node("parameter", name="buffer", ty="byte_view")
        seed = e.node("parameter", name="seed", ty="i32")
        first = e.node("view_byte", view=e.read(buffer), index=e.node("size", value=0))
        read_seed = e.read(seed)
        expression = e.binary("add", first, read_seed)
        function = e.function("example", [buffer, seed], expression)
        e.node("module", name="api", functions=[function], exports=[function])
        payload = [7, 255] * 1024
        one, two = [e.node("requirement", retained=True, statement=f"expected seed {number}",
                           targets=[function], inputs=[payload, number], expected_result=7+number)
                    for number in (2, 3)]
        e.commit(self.binary, self.graph)
        shared = self.state()
        self.assertEqual(shared["format"], 2)
        self.assertEqual(len(shared["byte_fixtures"]["content"]), 1)
        self.assertEqual(shared["nodes"][str(one)]["inputs"], [2])
        self.assertEqual(shared["nodes"][str(two)]["inputs"], [3])

        # Both encodings contain the same retained requirements. The historical
        # reader must hydrate them before comparing IDs, input values and types.
        inline = self.state()
        inline["format"] = 1
        inline.pop("byte_fixtures")
        inline["nodes"][str(one)]["inputs"] = [payload, 2]
        inline["nodes"][str(two)]["inputs"] = [payload, 3]
        self.graph.write_text(json.dumps(inline))
        parent = self.checkpoint()
        self.apply(self.replace(expression, "binary", op="subtract", left=first, right=read_seed))
        self.checkpoint()

        envelope, result = self.recover()
        self.assertFalse(envelope["isError"], result)
        self.assertEqual(result["reference_commit"], parent)
        self.assertEqual(result["verified_requirements"], [one, two])
        shared["revision"] += 2
        self.assertEqual(self.state(), shared)
        response, verified = call(self.binary, self.graph, "verify", {})
        self.assertFalse(response["isError"], verified)
        self.assertEqual([check["actual"] for check in verified["function_checks"]], [9, 10])

    def independent_examples(self, *, caller=False, executable=False):
        e = GraphEdits()
        a,b = e.integer(2),e.integer(4)
        f,g = e.function("left",[],a),e.function("right",[],b)
        exports = [f,g]
        if caller or executable:
            sum_ = e.binary("add",e.node("call",function=f,args=[]),e.node("call",function=g,args=[]))
            aggregate = e.function("aggregate",[],sum_)
            exports.append(aggregate)
        e.node("module",name="api",functions=exports,exports=exports)
        reqs = [
            e.node("requirement",retained=True,statement="left stays two",targets=[f],expected_result=2),
            e.node("requirement",retained=True,statement="right stays four",targets=[g],expected_result=4),
        ]
        extra = None
        if caller:
            extra = e.node("requirement",retained=True,statement="two paths stay balanced",targets=[aggregate],
                           expected_result=6)
        if executable:
            e.requests.append(dict(op="set_entry",entry=aggregate))
            extra = e.node("requirement",statement="command returns the combined score",targets=[aggregate],
                           exit_code=6)
        e.commit(self.binary,self.graph)
        return (a,b),reqs,extra,self.checkpoint()

    def test_repairs_disjoint_regressions_after_one_verified_preview(self):
        (a,b),reqs,_,reference = self.independent_examples()
        parent = self.graph.parent/"passing.spg.json"
        parent.write_bytes(self.graph.read_bytes())
        self.apply(self.replace(a,"i32",value=3),self.replace(b,"i32",value=5))
        fault = self.state()
        self.checkpoint()
        saved = self.graph.read_bytes()
        reply, preview = call(self.binary,self.graph,"verify",{"reference":parent.name})
        self.assertFalse(reply["isError"],preview)
        self.assertEqual(preview["snapshot_repair"]["nodes"],[a,b])
        self.assertNotIn("node",preview["snapshot_repair"])
        self.assertEqual([edit["id"] for edit in preview["suggested_call"]["arguments"]["edits"]],[a,b])
        self.assertEqual(self.graph.read_bytes(),saved)
        reply, applied = self.recover()
        self.assertFalse(reply["isError"],applied)
        self.assertEqual(applied["reference_commit"],reference)
        self.assertEqual(applied["snapshot_repair"]["nodes"],[a,b])
        self.assertEqual(applied["snapshot_repair"]["native_trials"],2)
        self.assertEqual(applied["verified_requirements"],reqs)
        fault["revision"]+=1
        fault["nodes"][str(a)]["value"]=2
        fault["nodes"][str(b)]["value"]=4
        self.assertEqual(self.state(),fault)

    def test_a_passing_caller_can_join_two_failed_roots(self):
        (a,b),_,_,_ = self.independent_examples(caller=True)
        self.apply(self.replace(a,"i32",value=3),self.replace(b,"i32",value=3))
        self.checkpoint()
        self.refusal("no_snapshot_repair")

    def test_combined_repair_must_preserve_the_new_execution_contract(self):
        (a,b),_,extra,_ = self.independent_examples(executable=True)
        self.apply(self.replace(a,"i32",value=3),self.replace(b,"i32",value=5))
        expected = self.state()["nodes"][str(extra)]
        expected["exit_code"] = 8
        self.apply(dict(op="replace",id=extra,node=expected))
        self.checkpoint()
        self.refusal("acceptance_failed")

    def test_ambiguity_in_one_component_preserves_all_faults(self):
        e = GraphEdits()
        a,b = [e.node("bool",value=False) for _ in range(2)]
        flag = e.binary("and",a,b)
        f = e.node("function",name="confirm",params=[],returns="bool",
                   body=e.node("block",statements=[]),result=flag)
        other = e.integer(2)
        g = e.function("score",[],other)
        e.node("module",name="api",functions=[f,g],exports=[f,g])
        for function,value in ((f,False),(g,2)):
            e.node("requirement",retained=True,statement="preserve an output",
                   targets=[function],expected_result=value)
        e.commit(self.binary,self.graph)
        self.checkpoint()
        self.apply(self.replace(a,"bool",value=True),self.replace(b,"bool",value=True),
                   self.replace(other,"i32",value=3))
        self.checkpoint()
        result = self.refusal("ambiguous_snapshot_repair")
        self.assertEqual([node["node"] for node in result["diagnostics"]],[a,b])
