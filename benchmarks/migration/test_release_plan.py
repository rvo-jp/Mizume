"""A release must retain and pass the checks approved before implementation."""

from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from benchmarks.native.native_format import library_name
from benchmarks.support import GraphEdits, call, git, regression_binary, run


class ReleasePlanTests(unittest.TestCase):
    binary = regression_binary()

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve()
        self.graph = self.project / "main.spg.json"
        git(self.project, "init", "--quiet")

    def checkpoint(self, title):
        git(self.project, "add", "--", self.graph.name)
        git(self.project, "commit", "--quiet", "-m", title)
        return git(self.project, "rev-parse", "HEAD").stdout.strip()

    def state(self):
        return json.loads(self.graph.read_bytes())

    def deliver(self, plan, edits, output, **arguments):
        return call(self.binary, self.graph, "deliver", dict(revision=self.state()["revision"],
                    plan_from=plan, edits=edits, output=output, **arguments))

    def refuse(self, plan, edits, output, status, requirement, **arguments):
        original = self.graph.read_bytes()
        reply, result = self.deliver(plan, edits, output, **arguments)
        self.assertTrue(reply["isError"], result)
        failure, = result["diagnostics"]
        self.assertEqual(failure["code"], "planned_requirements_unmet")
        report = failure["planned_requirements"]
        self.assertEqual(report["plan_commit"], plan)
        self.assertEqual(report[status], 1)
        self.assertEqual(report["items"][0]["id"], requirement)
        self.assertEqual(report["items"][0]["status"], status)
        self.assertFalse((self.project / output).exists())
        self.assertEqual(self.graph.read_bytes(), original)
        return report

    def test_release_rejects_omitted_and_rewritten_new_acceptance(self):
        initial = GraphEdits()
        param, = initial.parameters(["offset"])
        result = initial.integer(7)
        entry = initial.function("report", [param], result)
        initial.requests.append(dict(op="set_entry", entry=entry))
        old_example = initial.node("requirement", statement="The old invocation exits with seven", targets=[entry],
                                   inputs=[0], exit_code=7, retained=True)
        initial.commit(self.binary, self.graph)
        baseline = self.checkpoint("Approved prior release")
        plan = GraphEdits(1, self.state()["next_id"])
        proposal = dict(kind="requirement", statement="The new invocation exits with eight", targets=[entry],
                        inputs=[1], exit_code=8, retained=True)
        new_example = plan.node(**proposal)
        plan.node("requirement", statement="Review the public explanation", targets=[entry], retained=True)
        plan.commit(self.binary, self.graph)
        approval = self.checkpoint("Approve the new output example")
        planned_bytes = self.graph.read_bytes()

        update = GraphEdits(2, self.state()["next_id"])
        seven, offset = update.integer(7), update.read(param)
        update.requests.append(dict(op="replace", id=result, node=dict(kind="binary", op="add", left=seven, right=offset)))
        drop = [dict(op="set_requirement_retained", id=new_example, retained=False),
                dict(op="remove", id=new_example)]
        missing = [*update.requests[1:], *drop]
        plain = dict(revision=2, preserve_from=baseline, output="without-plan", edits=missing)
        reply, receipt = call(self.binary, self.graph, "deliver", plain)
        self.assertFalse(reply["isError"], receipt)
        self.assertEqual(receipt["verified_requirements"], [old_example])
        self.assertEqual(run([self.project / "without-plan", "1"], self.project, 5)[0], 8)

        self.graph.write_bytes(planned_bytes)
        rewritten = [dict(op="set_requirement_retained", id=new_example, retained=False),
                     dict(op="replace", id=new_example, node=dict(proposal, exit_code=7))]
        toolchain = self.project / "toolchain"
        toolchain.mkdir()
        clang = toolchain / "clang"
        trace = self.project / "compiler-touched"
        clang.write_text('#!/bin/sh\nprintf "called\\n" > "$MIZUME_COMPILER_TRACE"\nexit 88\n')
        clang.chmod(0o755)
        with patch.dict(os.environ, {"PATH": str(toolchain) + os.pathsep + os.environ["PATH"],
                                     "MIZUME_COMPILER_TRACE": str(trace)}):
            removed = self.refuse(approval, missing, "absent", "missing", new_example, preserve_from=baseline)
            report = self.refuse(approval, rewritten, "changed", "revised", new_example, preserve_from=baseline)
        self.assertEqual((removed["required"], removed["matched"], removed["satisfied"], removed["manual"]), (2, 1, 0, 1))
        self.assertEqual(report["stage"], "plan")
        self.assertIn("exit_code", report["items"][0]["changed_fields"])
        self.assertFalse(trace.exists())

        reply, accepted = self.deliver(approval, update.requests[1:], "report", preserve_from=baseline)
        self.assertFalse(reply["isError"], accepted)
        self.assertEqual(accepted["planned_requirements"]["satisfied"], 2)
        self.assertEqual(accepted["planned_requirements"]["manual"], 1)
        self.assertEqual(accepted["preservation"]["checks"]["status"], "passed")
        self.assertEqual(accepted["verified_requirements"], [old_example, new_example])
        self.assertEqual(accepted["artifact"]["status"], "published")
        for value in (0, 1):
            self.assertEqual(run([self.project / "report", str(value)], self.project, 5)[0], 7 + value)

        self.graph.write_bytes(planned_bytes)
        policies = self.project / "release-policy.json"
        config = dict(format=1, artifact="executable", preserve_from=baseline, plan_from=approval)
        request = dict(revision=2, edits=missing, output="unguarded-request")
        with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policies),
                                     "PATH": str(toolchain) + os.pathsep + os.environ["PATH"],
                                     "MIZUME_COMPILER_TRACE": str(trace)}):
            policies.write_text(json.dumps(dict(config, preserve_from="HEAD")))
            reply, refused = call(self.binary, self.graph, "deliver", request)
            self.assertTrue(reply["isError"], refused)
            self.assertEqual(refused["diagnostics"][0]["code"], "invalid_release_policy")
            policies.write_text(json.dumps(config))
            for override in (dict(plan_from=baseline), dict(preserve_from=approval),
                             dict(artifact="dylib"), dict(revise_requirements=[new_example]),
                             dict(revise_requirements_for=entry), dict(allow_toolchain_change=True)):
                reply, refused = call(self.binary, self.graph, "deliver", dict(request, **override))
                self.assertTrue(reply["isError"], refused)
                self.assertEqual(refused["diagnostics"][0]["code"], "release_policy_conflict")
            reply, refused = call(self.binary, self.graph, "deliver", request)
            self.assertTrue(reply["isError"], refused)
            problem, = refused["diagnostics"]
            self.assertEqual(problem["code"], "planned_requirements_unmet")
            self.assertEqual(problem["planned_requirements"]["plan_commit"], approval)
            self.assertEqual(problem["planned_requirements"]["missing"], 1)
        self.assertFalse(trace.exists())
        self.assertFalse((self.project / request["output"]).exists())
        self.assertEqual(self.graph.read_bytes(), planned_bytes)

        with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policies)}):
            reply, guarded = call(self.binary, self.graph, "deliver", dict(
                revision=2, edits=update.requests[1:], output="guarded"))
        self.assertFalse(reply["isError"], guarded)
        self.assertEqual(guarded["artifact"]["status"], "published")
        self.assertEqual(guarded["release_policy_sha256"], sha256(policies.read_bytes()).hexdigest())
        for field in ("preservation", "planned_requirements", "verified_requirements"):
            self.assertEqual(guarded[field], accepted[field])
        for value in (0, 1):
            self.assertEqual(run([self.project / "guarded", str(value)], self.project, 5)[0], 7 + value)

    def test_release_refuses_a_planned_structural_rule_that_is_still_pending(self):
        e = GraphEdits()
        entry = e.function("run", [], e.integer(7))
        boundary = e.node("c_export", symbol="run", function=entry, arity=0)
        e.node("requirement", statement="Check the native artifact", targets=[boundary], expected_result=7)
        arg, = e.parameters(["preset"])
        target = e.function("identity", [arg], e.read(arg))
        wrapper = e.function("wrapper", [], e.node("hole", ty="i32"))
        e.node("module", name="api", functions=[entry, target, wrapper], exports=[entry, target, wrapper])
        rule = e.node("requirement", statement="Wrapper delegates with four", targets=[wrapper], retained=True,
                      delegation={"function": target, "default": 4})
        e.commit(self.binary, self.graph)
        plan = self.checkpoint("Approve the outstanding structural condition")
        note = dict(op="insert", node=dict(kind="requirement", statement="Review documentation", targets=[entry]))
        report = self.refuse(plan, [note], library_name("pending"), "unchecked", rule, artifact="dylib")
        self.assertEqual(report["stage"], "verification")
        reply, accepted = self.deliver(plan, [dict(op="implement_delegation", requirement=rule)],
                                       library_name("ready"), artifact="dylib")
        self.assertFalse(reply["isError"], accepted)
        self.assertEqual(accepted["planned_requirements"]["satisfied"], 1)
        self.assertEqual(accepted["artifact"]["status"], "published")

    def test_release_plan_requires_the_stored_recovery_policy(self):
        e = GraphEdits()
        entry = e.function("run", [], e.integer(7))
        e.requests.append(dict(op="set_entry", entry=entry))
        e.node("module", name="api", functions=[entry], exports=[entry])
        example = e.node("requirement", statement="Return seven", targets=[entry],
                         exit_code=7, retained=True)
        policy = dict(kind="requirement", statement="Use prior return values in ambiguous recovery",
                      targets=[entry], retained=True, preserve_reference=True)
        stored = e.node(**policy)
        e.commit(self.binary, self.graph)
        plan = self.checkpoint("Approve the execution example and recovery policy")
        omit = [dict(op="set_requirement_retained", id=stored, retained=False),
                dict(op="remove", id=stored)]
        amend = [omit[0], dict(op="replace", id=stored,
                              node=dict(policy, statement="Use a different recovery policy"))]
        missing = self.refuse(plan, omit, "omitted", "missing", stored)
        revised = self.refuse(plan, amend, "amended", "revised", stored)
        for report in (missing, revised):
            self.assertEqual((report["required"], report["matched"], report["manual"]), (2, 1, 0))
            self.assertEqual(report["stage"], "plan")

        reply, verified = call(self.binary, self.graph, "verify", {})
        self.assertFalse(reply["isError"], verified)
        self.assertIn(stored, verified["structural"])
        reply, accepted = self.deliver(plan, [], "kept")
        self.assertFalse(reply["isError"], accepted)
        self.assertEqual(accepted["verified_requirements"], [example])
        self.assertEqual(accepted["planned_requirements"]["satisfied"], 2)
        self.assertEqual(accepted["planned_requirements"]["manual"], 0)
        self.assertEqual(run([self.project / "kept"], self.project, 5)[0], 7)

    def test_approved_revision_does_not_allow_regressions_in_other_saved_examples(self):
        e = GraphEdits()
        param, = e.parameters(["selection"])
        seven, selection = e.integer(7), e.read(param)
        result = e.binary("add", seven, selection)
        entry = e.function("report", [param], result)
        e.requests.append(dict(op="set_entry", entry=entry))
        fixtures = [dict(kind="requirement", statement=f"Exit for input {value}", targets=[entry],
                         inputs=[value], exit_code=7 + value, retained=True) for value in (0, 1)]
        untouched, allowed = [e.node(**fixture) for fixture in fixtures]
        e.commit(self.binary, self.graph)
        baseline = self.checkpoint("Approve the two original outputs")
        start = self.graph.read_bytes()

        def revise(id, fixture, code):
            return [dict(op="set_requirement_retained", id=id, retained=False),
                    dict(op="replace", id=id, node=dict(fixture, exit_code=code))]

        def checkpoint_plan(edit_list, description):
            self.graph.write_bytes(start)
            reply, receipt = call(self.binary, self.graph, "apply", dict(revision=1, edits=edit_list))
            self.assertFalse(reply["isError"], receipt)
            return self.checkpoint(description), self.graph.read_bytes()

        good_plan, good_bytes = checkpoint_plan(revise(allowed, fixtures[1], 9), "Approve input one only")
        wide_plan, _ = checkpoint_plan([*revise(allowed, fixtures[1], 9), *revise(untouched, fixtures[0], 8)],
                                       "Record a plan that also changes an unlisted output")
        output = "rejected"
        arguments = dict(preserve_from=baseline, revise_requirements=[allowed])
        before = self.graph.read_bytes()
        bad = dict(op="replace", id=seven, node=dict(kind="i32", value=8))
        reply, refused = self.deliver(wide_plan, [bad], output, **arguments)
        self.assertTrue(reply["isError"], refused)
        diagnostic, = refused["diagnostics"]
        self.assertEqual(diagnostic["code"], "release_preservation_failed")
        proof = diagnostic["release_preservation"]
        self.assertEqual(proof["approved_revisions"], [allowed])
        self.assertEqual(proof["checks"]["baseline_comparison"]["regression"], 1)
        self.assertEqual(proof["items"][0]["id"], untouched)
        self.assertEqual(self.graph.read_bytes(), before)
        self.assertFalse((self.project / output).exists())

        self.graph.write_bytes(good_bytes)
        update = GraphEdits(2, self.state()["next_id"])
        other_selection = update.read(param)
        twice = update.binary("add", selection, other_selection)
        update.requests.append(dict(op="replace", id=result, node=dict(kind="binary", op="add", left=seven, right=twice)))
        edits = update.requests[1:]
        reply, unapproved = self.deliver(good_plan, edits, "unapproved", preserve_from=baseline)
        self.assertTrue(reply["isError"], unapproved)
        self.assertEqual(unapproved["diagnostics"][0]["code"], "release_preservation_failed")
        reply, invalid = self.deliver(good_plan, edits, "wrong-id", preserve_from=baseline, revise_requirements=[untouched])
        self.assertTrue(reply["isError"], invalid)
        self.assertEqual(invalid["diagnostics"][0]["code"], "invalid_requirement_revision")
        self.assertEqual(self.graph.read_bytes(), good_bytes)
        reply, accepted = self.deliver(good_plan, edits, "report", **arguments)
        self.assertFalse(reply["isError"], accepted)
        preservation = accepted["preservation"]
        self.assertEqual(preservation["approved_revisions"], [allowed])
        self.assertEqual(preservation["checks"]["baseline_comparison"]["passes_in_both"], 1)
        self.assertEqual(accepted["planned_requirements"]["satisfied"], 2)
        for value in (0, 1):
            self.assertEqual(run([self.project / "report", str(value)], self.project, 5)[0], 7 + 2 * value)


    def test_approved_target_revises_more_than_sixty_four_checks_without_authorizing_other_targets(self):
        e = GraphEdits()
        param, = e.parameters(["selection"])
        selection = e.read(param)
        entry = e.function("report", [param], selection)
        other_value = e.integer(7)
        other = e.function("other", [], other_value)
        e.node("module", name="independent", functions=[other], exports=[other])
        e.requests.append(dict(op="set_entry", entry=entry))
        examples = [dict(kind="requirement", statement=f"Exit for input {value}", targets=[entry],
                         inputs=[value], exit_code=value, retained=True) for value in range(1, 71)]
        ids = [e.node(**example) for example in examples]
        other_example = dict(kind="requirement", statement="Other still returns seven", targets=[other],
                             expected_result=7, retained=True)
        other_id = e.node(**other_example)
        e.commit(self.binary, self.graph)
        baseline = self.checkpoint("Approve the former entry and independent function")
        start = self.graph.read_bytes()

        def revised(identifier, replacement):
            return [dict(op="set_requirement_retained", id=identifier, retained=False),
                    dict(op="replace", id=identifier, node=replacement)]

        plan = [edit for value, identifier, example in zip(range(1, 71), ids, examples, strict=True)
                for edit in revised(identifier, dict(example, exit_code=2 * value))]

        def approve(edits, title):
            self.graph.write_bytes(start)
            reply, receipt = call(self.binary, self.graph, "apply", dict(revision=1, edits=edits))
            self.assertFalse(reply["isError"], receipt)
            return self.checkpoint(title), self.graph.read_bytes()

        approved, approved_bytes = approve(plan, "Approve the entry's new outputs")
        wide, wide_bytes = approve([*plan, *revised(other_id, dict(other_example, statement="Other returns eight", expected_result=8))],
                                   "Record a plan that also changes an independent function")

        def implementation():
            draft = GraphEdits(2, self.state()["next_id"])
            left, right = draft.read(param), draft.read(param)
            draft.requests.append(dict(op="replace", id=selection, node=dict(
                kind="binary", op="add", left=left, right=right)))
            return draft.requests[1:]

        def rejected(plan, options, status, edits):
            before = self.graph.read_bytes()
            reply, result = self.deliver(plan, edits, "refused", **options)
            self.assertTrue(reply["isError"], result)
            self.assertEqual(result["diagnostics"][0]["code"], status)
            self.assertEqual(self.graph.read_bytes(), before)
            self.assertFalse((self.project / "refused").exists())
            return result["diagnostics"][0]

        self.assertEqual(self.graph.read_bytes(), wide_bytes)
        extra = dict(op="replace", id=other_value, node=dict(kind="i32", value=8))
        scope = dict(preserve_from=baseline, revise_requirements_for=entry)
        diagnostic = rejected(wide, scope, "release_preservation_failed", [*implementation(), extra])
        self.assertEqual(diagnostic["release_preservation"]["checks"]["baseline_comparison"]["regression"], 1)
        self.assertEqual(diagnostic["release_preservation"]["approved_revision_scope"]["count"], len(ids))

        self.graph.write_bytes(approved_bytes)
        edits = implementation()
        rejected(approved, dict(preserve_from=baseline, revise_requirements=ids), "invalid_arguments", edits)
        rejected(approved, dict(scope, revise_requirements=[ids[0]]), "invalid_arguments", edits)
        rejected(approved, dict(revise_requirements_for=entry), "invalid_arguments", edits)
        rejected(approved, dict(scope, revise_requirements_for=other), "invalid_requirement_revision", edits)
        reply, result = self.deliver(approved, edits, "report", receipt="summary", **scope)
        self.assertFalse(reply["isError"], result)
        self.assertEqual(result["artifact"]["status"], "published")
        self.assertEqual(result["preservation"]["approved_revision_scope"],
                         {"target":entry, "count":len(ids), "sample_ids":ids[:4]})
        self.assertEqual(result["verified_requirements_count"], len(ids) + 1)
        self.assertEqual(result["preservation"]["checks"]["status"], "passed")
        for value in (1, 70):
            self.assertEqual(run([self.project / "report", str(value)], self.project, 5)[0], 2 * value)

if __name__ == "__main__":
    unittest.main()
