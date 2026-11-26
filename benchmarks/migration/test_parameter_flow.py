"""Verify parameter propagation is scoped, works through recursion, and edits atomically."""

import ctypes
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from benchmarks.migration.api_migration import GraphEdits, ROOT, run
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

    def test_repair_threads_to_a_new_private_relay_and_preserves_an_outside_caller(self):
        with TemporaryDirectory() as work:
            root = Path(work).resolve()
            project = root / "repair.spg.json"
            edit, _, _ = graph(self.binary, project, 3)
            request = dict(edit, retain_parameter_flow="Keep the selected budget through additional relays")
            saved, _ = step(self.binary, project, "apply", dict(revision=1, edits=[request]))
            requirement = saved["refactorings"][0]["propagated_parameter"]["requirement"]
            before = project.read_bytes()
            state = json.loads(before)
            nodes = state["nodes"]
            module, = [(int(id), node) for id, node in nodes.items() if node["kind"] == "module"]

            def edits(previous):
                e = GraphEdits(state["revision"], state["next_id"])
                # This preexisting name belongs to payload and must keep its meaning.
                parameter, = e.parameters(["budget"])
                former = e.integer(previous)
                target = e.node("call", function=edit["target"], args=[e.read(parameter), former])
                relay = e.function("extra_encoding", [parameter], target)
                for name in ("configured", "legacy"):
                    caller = next(fn for fn in nodes.values()
                                  if fn["kind"] == "function" and fn["name"] == name)
                    original = e.node(**nodes[str(caller["result"])])
                    extra = e.node("call", function=relay, args=[e.integer(3)])
                    e.requests.append(dict(op="replace", id=caller["result"],
                                           node=dict(kind="binary", op="add", left=original, right=extra)))
                module_id, original = module
                e.requests.append(dict(op="replace", id=module_id,
                                       node=dict(original, functions=[*original["functions"], relay])))
                return e.requests[1:], former, relay

            repair = dict(op="enforce_parameter_flow", requirement=requirement)
            for previous, diagnosis in ((DEFAULT, "parameter_flow_violation"),
                                         (DEFAULT + 1, "parameter_previous_value_mismatch")):
                trial, argument, relay = edits(previous)
                offered = trial if previous == DEFAULT else [*trial, repair]
                failed, _ = step(self.binary, project, "apply", dict(revision=2, edits=offered), ok=False)
                item = failed["diagnostics"][0]
                self.assertEqual(item["code"], diagnosis)
                self.assertEqual(item["node"], relay if previous == DEFAULT else argument)
                self.assertEqual(project.read_bytes(), before)

            trial, _, relay = edits(DEFAULT)
            result, _ = step(self.binary, project, "apply", dict(revision=2, edits=[*trial, repair]))
            receipt, = result["refactorings"]
            self.assertEqual(receipt["parameter_flow_repair"], dict(
                requirement=requirement, added_parameters=1, forwarded_calls=1,
                fallback_calls=1, target_calls=1,
            ))
            current = json.loads(project.read_bytes())["nodes"]
            params = current[str(relay)]["params"]
            self.assertEqual([current[str(id)]["name"] for id in params], ["budget", "budget_2"])
            self.assertEqual(current[str(requirement)], nodes[str(requirement)])
            output = library_name("repaired")
            step(self.binary, project, "build", dict(artifact="dylib", output=output))
            library = ctypes.CDLL(str(root / output))
            self.assertEqual(library.configured(23, 0, 0, 50), 46053)
            self.assertEqual(library.legacy(0, 0, 50), 14053)
            self.assertEqual(library.second(23, 0, 0, 50), 23050)


    def test_merge_replays_a_common_parameter_policy_without_losing_either_change(self):
        for mode in ("compatible", "different_value", "native_conflict", "unapproved_policy"):
            with self.subTest(mode=mode), TemporaryDirectory() as work:
                root = Path(work).resolve()
                common = root / "common.spg.json"
                local = root / "local.spg.json"
                incoming = root / "incoming.spg.json"
                propagate, _, _ = graph(self.binary, common, 3)
                retained = dict(propagate, retain_parameter_flow="Preserve the selected budget on every reachable path")
                state = json.loads(common.read_bytes())
                if mode != "unapproved_policy":
                    step(self.binary, common, "apply", dict(revision=state["revision"], edits=[retained]))
                state = json.loads(common.read_bytes())
                nodes = state["nodes"]

                def function(name, items):
                    return next(node for node in items.values()
                                if node["kind"] == "function" and node["name"] == name)

                def include_call(e, caller, items, helper):
                    previous = e.node(**items[str(caller["result"])])
                    added = e.node("call", function=helper, args=[e.integer(3)])
                    e.requests.append(dict(op="replace", id=caller["result"],
                                           node=dict(kind="binary", op="add", left=previous, right=added)))

                setup = GraphEdits(state["revision"], state["next_id"])
                value, = setup.parameters(["value"])
                helper = setup.function("extra", [value], setup.read(value))
                module, = [(int(id), node) for id, node in nodes.items() if node["kind"] == "module"]
                setup.requests.append(dict(op="replace", id=module[0], node=dict(
                    module[1], functions=[*module[1]["functions"], helper])))
                include_call(setup, function("legacy", nodes), nodes, helper)
                shared_export = next(int(id) for id, node in nodes.items()
                                     if node["kind"] == "c_export" and node["symbol"] == "second")
                setup.node("requirement", statement="Keep the second published entry", retained=True,
                           targets=[shared_export], inputs=[DEFAULT, 0, 0, 5], expected_result=7005)
                setup.commit(self.binary, common)
                code, output, error, _ = run([self.binary, "track-ids", common], root, 30)
                self.assertEqual(code, 0, output or error)
                original = common.read_bytes()
                for project in (local, incoming):
                    project.write_bytes(original)

                state = json.loads(original)
                nodes = state["nodes"]
                left = GraphEdits(state["revision"], state["next_id"])
                include_call(left, function("configured", nodes), nodes, helper)
                if mode == "native_conflict":
                    export = next(int(id) for id, node in nodes.items()
                                  if node["kind"] == "c_export" and node["symbol"] == "configured")
                    left.node("requirement", statement="This branch keeps the new call at three", retained=True,
                              targets=[export], inputs=[23, 0, 0, 50], expected_result=23053)
                if mode == "unapproved_policy":
                    left.requests.append(retained)
                left.commit(self.binary, local)

                right = GraphEdits(state["revision"], state["next_id"])
                budget = DEFAULT + int(mode == "different_value")
                args = [right.read(value), right.integer(budget)]
                right.requests.append(dict(op="replace", id=nodes[str(helper)]["result"],
                                           node=dict(kind="call", function=propagate["target"], args=args)))
                right.commit(self.binary, incoming)
                outgoing = local.read_bytes()
                other = incoming.read_bytes()

                code, output, error, _ = run([self.binary, "merge-driver", common, local, incoming], root, 30)
                self.assertTrue(output, error)
                result = json.loads(output)
                if mode == "compatible":
                    self.assertEqual(code, 0, result)
                    replay = result["parameter_flow_replay"]
                    self.assertEqual({key: replay[key] for key in ("added_parameters", "forwarded_calls",
                                                                  "fallback_calls", "target_calls")},
                                     dict(added_parameters=1, forwarded_calls=1, fallback_calls=1, target_calls=1))
                    self.assertEqual(result["verified_requirements"], 1)
                    output = library_name("merged")
                    step(self.binary, local, "build", dict(artifact="dylib", output=output))
                    library = ctypes.CDLL(str(root / output))
                    self.assertEqual(library.configured(23, 0, 0, 50), 46053)
                    self.assertEqual(library.legacy(0, 0, 50), 14053)
                    self.assertEqual(library.second(23, 0, 0, 50), 23050)
                else:
                    expected = {
                        "different_value": "parameter_previous_value_mismatch",
                        "native_conflict": "function_example_failed",
                        "unapproved_policy": "parameter_flow_merge_needs_approval",
                    }[mode]
                    self.assertEqual(code, 1, result)
                    self.assertIn(expected, [item["code"] for item in result["diagnostics"]])
                    self.assertEqual(local.read_bytes(), outgoing)
                self.assertEqual(common.read_bytes(), original)
                self.assertEqual(incoming.read_bytes(), other)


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
