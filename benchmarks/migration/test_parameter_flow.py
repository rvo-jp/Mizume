"""Verify parameter propagation is scoped, works through recursion, and edits atomically."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.migration.parameter_flow import DEFAULT, calibrated, grade, graph, step
from benchmarks.native.native_format import library_name


class ParameterFlowTests(unittest.TestCase):
    binary = ROOT / "target/release/mizume"

    def test_selected_roots_and_legacy_callers_keep_their_context_through_recursion(self):
        with TemporaryDirectory() as work:
            result = calibrated(self.binary, Path(work).resolve(), 3)
            self.assertEqual(result["results_before"], 48)
            self.assertEqual(result["results_after"], 48)
            self.assertEqual(result["propagated"]["fallback_calls"], 1)

    def test_unknown_prior_args_and_unselected_public_signatures_refuse_the_whole_batch(self):
        with TemporaryDirectory() as work:
            root = Path(work).resolve()
            for mode, issue in (("conflict", "parameter_previous_value_mismatch"),
                                ("public_gap", "parameter_crosses_public_boundary")):
                with self.subTest(mode=mode):
                    project = root / f"{mode}.spg.json"
                    edit, argument, boundary = graph(self.binary, project, 3, **{mode: True})
                    saved = project.read_bytes()
                    response, _ = step(self.binary, project, "apply", dict(revision=1, edits=[edit]), ok=False)
                    self.assertEqual(response["diagnostics"][0]["code"], issue)
                    self.assertEqual(response["diagnostics"][0]["node"],
                                     argument if mode == "conflict" else boundary)
                    self.assertEqual(project.read_bytes(), saved)

    def test_saved_flow_tracks_new_calls_but_leaves_relay_parameter_order_free(self):
        with TemporaryDirectory() as work:
            root = Path(work).resolve()
            project = root / "retained.spg.json"
            edit, original_argument, _ = graph(self.binary, project, 3)
            request = dict(edit, retain_parameter_flow="Pass the selected budget to every scoped encoding")
            applied, _ = step(self.binary, project, "apply", dict(revision=1, edits=[request]))
            requirement = applied["refactorings"][0]["propagated_parameter"]["requirement"]
            saved = project.read_bytes()
            snapshot = json.loads(saved)
            nodes = snapshot["nodes"]
            assert snapshot["revision"] == 2
            policy = nodes[str(requirement)]
            self.assertEqual(policy["parameter_flow"], dict(
                sources=edit["sources"], target_parameter=edit["target_parameter"], previous=DEFAULT,
            ))
            verified, _ = step(self.binary, project, "verify", {})
            self.assertIn(requirement, verified["structural"])

            leaf_id, leaf = next((int(id), fn) for id, fn in nodes.items()
                                 if fn["kind"] == "function" and fn["name"] == "route_0_1")
            original_call = nodes[str(leaf["result"])]
            self.assertEqual(original_call["args"][-1], original_argument)
            mutation = GraphEdits(2, snapshot["next_id"])
            duplicate = mutation.node(**original_call)
            new_budget = mutation.integer(DEFAULT)
            fresh = mutation.node("call", function=edit["target"],
                                  args=[mutation.integer(1), new_budget])
            mutation.requests.append(dict(op="replace", id=leaf["result"],
                node=dict(kind="binary", op="add", left=duplicate, right=fresh)))
            refused, _ = step(self.binary, project, "apply",
                              dict(revision=2, edits=mutation.requests[1:]), ok=False)
            self.assertEqual(refused["diagnostics"][0]["code"], "parameter_flow_violation")
            self.assertEqual(refused["diagnostics"][0]["node"], new_budget)
            self.assertEqual(project.read_bytes(), saved)

            legacy = next(fn for fn in nodes.values()
                          if fn["kind"] == "function" and fn["name"] == "legacy")
            fallback = nodes[str(legacy["result"])]["args"][-1]
            refused, _ = step(self.binary, project, "apply", dict(revision=2, edits=[
                dict(op="replace", id=fallback, node=dict(kind="i32", value=DEFAULT + 1))
            ]), ok=False)
            self.assertEqual(refused["diagnostics"][0]["code"], "parameter_flow_violation")
            self.assertEqual(project.read_bytes(), saved)

            def rotate(items):
                return items[-1:] + items[:-1]

            reordering = [dict(op="replace", id=leaf_id, node=dict(leaf, params=rotate(leaf["params"])))]
            for id, node in nodes.items():
                if node["kind"] == "call" and node["function"] == leaf_id:
                    reordering.append(dict(op="replace", id=int(id), node=dict(node, args=rotate(node["args"]))))
            step(self.binary, project, "apply", dict(revision=2, edits=reordering))
            self.assertEqual(json.loads(project.read_bytes())["nodes"][str(requirement)], policy)
            self.assertEqual(grade(self.binary, project, "reordered", 3, True), 48)

    def test_old_flow_remains_a_publication_requirement_after_deletion(self):
        with TemporaryDirectory() as work:
            root = Path(work).resolve()
            project = root / "publication.spg.json"
            edit, argument, _ = graph(self.binary, project, 3)
            request = dict(edit, retain_parameter_flow="Selected sources supply the target budget")
            receipt, _ = step(self.binary, project, "apply", dict(revision=1, edits=[request]))
            rule = receipt["refactorings"][0]["propagated_parameter"]["requirement"]
            state = json.loads(project.read_bytes())
            legacy = next(int(id) for id, node in state["nodes"].items()
                          if node["kind"] == "c_export" and node["symbol"] == "legacy")
            functions = GraphEdits(state["revision"], state["next_id"])
            functions.node("requirement", statement="Preserve the independent legacy C entry", retained=True,
                           targets=[legacy], inputs=[0, 0, 0], expected_result=1000 * DEFAULT)
            functions.commit(self.binary, project)
            git(root, "init", "--quiet")
            git(root, "add", project.name)
            git(root, "commit", "--quiet", "-m", "Approve the parameter policy and the native example")
            approval = git(root, "rev-parse", "HEAD").stdout.strip()
            saved = project.read_bytes()
            request = dict(revision=3, artifact="dylib", output=library_name("broken"),
                           preserve_from=approval, edits=[
                dict(op="set_requirement_retained", id=rule, retained=False),
                dict(op="remove", id=rule),
                dict(op="replace", id=argument, node=dict(kind="i32", value=DEFAULT)),
            ])
            refused, _ = step(self.binary, project, "deliver", request, ok=False)
            issue, = refused["diagnostics"]
            self.assertEqual(issue["code"], "release_preservation_failed")
            self.assertEqual(issue["release_preservation"]["checks"]["old_rules"]["failed"], 1)
            self.assertEqual(project.read_bytes(), saved)
            self.assertFalse((root / request["output"]).exists())


if __name__ == "__main__":
    unittest.main()
