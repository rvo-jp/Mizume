"""A release must retain and pass the checks approved before implementation."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from api_migration import GraphEdits, ROOT, run
from concurrent_git import git
from literal_repair_replay import call


class ReleasePlanTests(unittest.TestCase):
    binary = ROOT / "target/release/coctra"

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
        removed = self.refuse(approval, missing, "absent", "missing", new_example, preserve_from=baseline)
        self.assertEqual((removed["required"], removed["satisfied"], removed["manual"]), (2, 1, 1))
        self.graph.write_bytes(planned_bytes)
        rewritten = [dict(op="set_requirement_retained", id=new_example, retained=False),
                     dict(op="replace", id=new_example, node=dict(proposal, exit_code=7))]
        report = self.refuse(approval, rewritten, "changed", "revised", new_example, preserve_from=baseline)
        self.assertIn("exit_code", report["items"][0]["changed_fields"])

        reply, accepted = self.deliver(approval, update.requests[1:], "report", preserve_from=baseline)
        self.assertFalse(reply["isError"], accepted)
        self.assertEqual(accepted["planned_requirements"]["satisfied"], 2)
        self.assertEqual(accepted["planned_requirements"]["manual"], 1)
        self.assertEqual(accepted["preservation"]["checks"]["status"], "passed")
        self.assertEqual(accepted["verified_requirements"], [old_example, new_example])
        self.assertEqual(accepted["artifact"]["status"], "published")
        for value in (0, 1):
            self.assertEqual(run([self.project / "report", str(value)], self.project, 5)[0], 7 + value)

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
        self.refuse(plan, [note], "pending.dylib", "unchecked", rule, artifact="dylib")
        reply, accepted = self.deliver(plan, [dict(op="implement_delegation", requirement=rule)],
                                       "ready.dylib", artifact="dylib")
        self.assertFalse(reply["isError"], accepted)
        self.assertEqual(accepted["planned_requirements"]["satisfied"], 1)
        self.assertEqual(accepted["artifact"]["status"], "published")


if __name__ == "__main__":
    unittest.main()
