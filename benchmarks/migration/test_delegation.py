"""Persistent compatibility requirements checked across independent Kernel sessions."""

import json
from pathlib import Path
import tempfile
import unittest

from benchmarks.migration.api_migration import ARTIFACTS, GraphEdits, ROOT, inspect_solution, run, submit
from benchmarks.agents.compare import BuildError


class DelegationTests(unittest.TestCase):
    binary = ROOT / "target/release/mizume"

    def test_forwarding_and_explicit_contract_revision(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            graph = directory / ARTIFACTS["mizume"]
            edits = GraphEdits()
            params = edits.parameters(("a", "b"))
            flag = edits.node("parameter", name="enabled", ty="bool")
            callee = edits.function("new", [*params, flag], edits.read(params[0]))
            # Use the same parameter types in two positions to test reordering that type checks.
            old_params = edits.parameters(("x", "y"))
            reads = [edits.read(p) for p in old_params]
            default = edits.node("bool", value=True)
            call = edits.node("call", function=callee, args=[*reads, default])
            wrapper = edits.function("old", old_params, call)
            module = edits.node("module", name="api", functions=[wrapper, callee], exports=[callee, wrapper])
            contract = {"kind": "requirement", "statement": "Forward to the new API with the flag enabled",
                        "targets": [wrapper], "delegation": {"function": callee, "default": True}, "retained": True}
            guard = edits.node(**contract)
            edits.commit(self.binary, graph)
            state, _ = inspect_solution(self.binary, graph)
            report, = submit(self.binary, graph, [{"op": "verify"}])
            self.assertEqual((report["structural"], report["checks"], report["manual"]), ([guard], [], []))

            def apply(changes):
                args = {"revision": state["revision"], "edits": changes}
                code, output, _, _ = run([self.binary, "call", graph, "apply", json.dumps(args)], directory, 5)
                self.assertIn(code, (0, 1))
                return json.loads(output)

            nodes = state["nodes"]

            def replace(node_id, **fields):
                return {"op": "replace", "id": node_id, "node": {**nodes[str(node_id)], **fields}}

            for change in (replace(default, value=False), replace(call, args=[*reversed(reads), default]),
                           replace(module, exports=[callee])):
                error, = apply([change])["diagnostics"]
                self.assertEqual(error["code"], "delegation_mismatch")
                self.assertEqual(error["node"], guard)
                self.assertEqual(error["delegation"], {"function": callee, "default": True, "wrapper": wrapper})
            self.assertIn("invalid_delegation", [d["code"] for d in apply([replace(module, exports=[wrapper])])["diagnostics"]])
            edit_contract = replace(guard, delegation={"function": callee, "default": False})
            self.assertEqual(apply([edit_contract])["diagnostics"][0]["code"], "retained_requirement")
            self.assertEqual(inspect_solution(self.binary, graph)[0], state)

            # A new revision can deliberately adopt a different default and protect the revised requirement.
            receipt = apply([{"op": "set_requirement_retained", "id": guard, "retained": False},
                             edit_contract, replace(default, value=False)])
            self.assertEqual(receipt["revision"], state["revision"] + 1)
            revised, _ = inspect_solution(self.binary, graph)
            self.assertTrue(revised["nodes"][str(guard)]["retained"])
            self.assertFalse(revised["nodes"][str(guard)]["delegation"]["default"])
            with self.assertRaises(BuildError) as error:
                submit(self.binary, graph, [{"op": "begin", "revision": revised["revision"]},
                                            replace(default, value=True), {"op": "commit"}])
            self.assertIn("delegation_mismatch", error.exception.codes)
