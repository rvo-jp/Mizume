"""Check integer repair alternatives against committed, native behavior."""
import json
from pathlib import Path
import tempfile
import unittest

from benchmarks.migration.api_migration import ARTIFACTS
from benchmarks.support import GraphEdits, regression_binary, run, submit


class LiteralRepairTests(unittest.TestCase):
    binary = regression_binary()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.graph = Path(tmp.name) / ARTIFACTS["mizume"]
        self.edit = GraphEdits()

    def save(self, functions, checks):
        self.edit.node("module", name="api", functions=functions, exports=functions)
        for func, inputs, result in checks:
            self.edit.node("requirement", statement="Check public result", targets=[func],
                           inputs=inputs, expected_result=result)
        self.edit.commit(self.binary, self.graph)

    def verify(self):
        result, = submit(self.binary, self.graph, [{"op": "verify"}])
        return result

    def call(self, tool, arguments):
        _, out, _, _ = run([self.binary, "call", self.graph, tool, json.dumps(arguments)], self.graph.parent, 15)
        return json.loads(out)

    def apply(self, report, site, value):
        edit = {"op": "replace", "id": site, "node": {"kind": "i32", "value": value}}
        args = {"revision": report["revision"], "edits": [edit], "verify": True}
        _, out, _, _ = run([self.binary, "call", self.graph, "apply", json.dumps(args)], self.graph.parent, 15)
        return json.loads(out)

    def repair(self, revision, *extra, verify=False):
        args = {"revision": revision, "edits": [{"op": "repair_literal"}, *extra], "verify": verify}
        _, out, _, _ = run([self.binary, "call", self.graph, "apply", json.dumps(args)], self.graph.parent, 15)
        return json.loads(out)

    def test_atomic_repair_with_revision_and_auditable_receipt(self):
        e = self.edit
        n, delta = e.parameters(("n", "offset"))
        new = e.function("shift", [n, delta], e.binary("add", e.read(n), e.read(delta)))
        arg, = e.parameters(("amount",))
        default = e.integer(-3)
        wrapper = e.function("legacy", [arg], e.node("call", function=new, args=[e.read(arg), default]))
        self.save([new, wrapper], [(wrapper, [0], 3), (wrapper, [2**31-1], -(2**31)+2), (new, [0, -1], -1)])
        before = self.graph.read_bytes()
        report = self.verify()
        rev = report["revision"]
        self.assertEqual(self.repair(rev-1)["diagnostics"][0]["code"], "stale_revision")
        self.assertEqual(self.repair(rev, {"op": "remove", "id": default})["diagnostics"][0]["code"], "invalid_edit")
        self.assertEqual(self.graph.read_bytes(), before)
        action = self.call("verify", {})["suggested_call"]
        self.assertEqual(action, {"tool":"apply", "arguments":{"revision":rev,"edits":[{"op":"repair_literal"}]}})
        self.assertEqual(self.graph.read_bytes(), before)
        receipt = self.call(action["tool"], action["arguments"])
        self.assertEqual(receipt["literal_repair"], {"function": wrapper, "literal": default, "previous": -3,
                                                   "value": 3, "checked_examples": 2})
        self.assertEqual(receipt["verified_requirements"], [c["requirement"] for c in report["function_checks"]])
        actual = json.loads(self.graph.read_bytes())
        expected = json.loads(before)
        expected["revision"] += 1
        expected["nodes"][str(default)]["value"] = 3
        self.assertEqual(actual, expected)
        self.assertNotIn("suggested_call", self.call("verify", {}))
        self.assertEqual(self.call(action["tool"], action["arguments"])["diagnostics"][0]["revision"],
                         {"current":rev+1, "requested":rev})
        self.assertEqual(self.repair(rev+1)["diagnostics"][0]["code"], "no_failing_function_example")

    def test_all_local_choices_including_negative_coefficient(self):
        e = self.edit
        first, second = e.integer(19), e.integer(-3)
        fn = e.function("balance", [], e.binary("subtract", first, second))
        self.save([fn], [(fn, [], 16)])
        before = self.graph.read_bytes()
        report = self.verify()
        self.assertEqual(self.graph.read_bytes(), before)
        self.assertNotIn("suggested_call", self.call("verify", {}))
        self.assertEqual(self.repair(report["revision"])["diagnostics"][0]["code"], "ambiguous_literal_repair")
        self.assertEqual(self.graph.read_bytes(), before)
        group, = report["literal_repairs"]
        self.assertEqual(group, {"function": fn, "checked_examples": 1, "alternatives": [
            {"literal": first, "current": 19, "value": 13}, {"literal": second, "current": -3, "value": 3}]})
        for alt in group["alternatives"]:
            self.graph.write_bytes(before)
            receipt = self.apply(report, alt["literal"], alt["value"])
            self.assertEqual(len(receipt["verified_requirements"]), 1)
            self.assertNotIn("literal_repairs", self.verify())

    def test_dependency_examples_distinguish_two_valid_ordinary_repairs(self):
        e = self.edit
        first, second = e.parameters(("first", "second"))
        add = e.function("sum", [first, second], e.binary("add", e.read(first), e.read(second)))
        a, b = e.parameters(("a", "b"))
        diff = e.function("difference", [a, b], e.binary("subtract", e.read(b), e.read(a)))
        a, b = e.parameters(("a", "b"))
        left = e.function("keep_first", [a, b], e.read(a))
        x, y = e.integer(4), e.integer(-3)
        client = e.function("client", [], e.node("call", function=add, args=[x, y]))
        self.save([add, diff, left, client], [(client, [], 7)])
        report = self.verify()
        self.assertEqual([c["literal"] for c in report["literal_repairs"][0]["alternatives"]], [x, y])
        snapshot = json.loads(self.graph.read_bytes())
        for stub, wanted in ((diff, -1), (left, 4), (diff, 0)):
            e = GraphEdits(snapshot["revision"], snapshot["next_id"])
            e.node("requirement", statement="Test dependency", targets=[client], inputs=[], expected_result=wanted,
                   substitute={"function":add, "replacement":stub})
            e.commit(self.binary, self.graph)
            report = self.verify()
            before = self.graph.read_bytes()
            applied = self.repair(report["revision"])
            if wanted == 0:
                self.assertNotIn("literal_repairs", report)
                self.assertEqual(applied["diagnostics"][0]["code"], "no_literal_repair")
                self.assertEqual(before, self.graph.read_bytes())
            else:
                # Both a failing alternative and a passing alternative with zero sensitivity to y
                # can distinguish y from x. All normal and substituted native tests must still pass.
                self.assertEqual(applied["literal_repair"], {"function":client, "literal":y, "previous":-3,
                                                            "value":3, "checked_examples":2})
                self.assertEqual(len(applied["verified_requirements"]), 2)
                self.assertTrue(all(c["passed"] for c in self.verify()["function_checks"]))
            self.graph.write_text(json.dumps(snapshot))

    def test_even_coefficient_preserves_the_full_solution_set(self):
        e = self.edit
        n, = e.parameters(("n",))
        twice = e.function("double", [n], e.binary("add", e.read(n), e.read(n)))
        x = e.integer(0)
        wrapper = e.function("read", [], e.node("call", function=twice, args=[x]))
        self.save([twice, wrapper], [(wrapper, [], -2)])
        before = self.graph.read_bytes()
        report = self.verify()
        alt, = report["literal_repairs"][0]["alternatives"]
        self.assertEqual(alt, {"literal": x, "current": 0, "residue": 2**31-1, "modulus": 2**31})
        self.assertEqual(self.repair(report["revision"])["diagnostics"][0]["code"], "ambiguous_literal_repair")
        self.assertEqual(self.graph.read_bytes(), before)
        for value in (-1, 2**31-1):
            self.graph.write_bytes(before)
            self.assertIn("verified_requirements", self.apply(report, x, value))

    def test_target_examples_agree_but_another_contract_refuses_commit(self):
        e = self.edit
        x = e.integer(2)
        target = e.function("target", [], x)
        caller = e.function("observer", [], e.node("call", function=target, args=[]))
        self.save([target, caller], [(target, [], 0), (caller, [], 2)])
        before = self.graph.read_bytes()
        report = self.verify()
        alt, = report["literal_repairs"][0]["alternatives"]
        diagnostics = self.apply(report, alt["literal"], alt["value"])["diagnostics"]
        self.assertEqual([(d["code"], d["function_result"]["function"]) for d in diagnostics],
                         [("function_example_failed", caller)])
        action = self.call("verify", {})["suggested_call"]
        self.assertEqual(self.call(action["tool"], action["arguments"])["diagnostics"][0]["code"], "function_example_failed")
        self.assertEqual(self.graph.read_bytes(), before)

        # A failed JSON Lines edit also preserves prior work in the open transaction.
        requests = [{"op": "begin", "revision": report["revision"]}, {"op": "insert", "node": {
            "kind": "module", "name": "other", "functions": [], "exports": []}}, {"op": "inspect", "view": "draft"},
            {"op": "repair_literal"}, {"op": "inspect", "view": "draft"}, {"op": "rollback"}]
        code, out, err, _ = run([self.binary, "session", self.graph], self.graph.parent, 15,
                                 "\n".join(map(json.dumps, requests)) + "\n")
        self.assertEqual(code, 0, err)
        replies = list(map(json.loads, out.splitlines()))
        self.assertEqual(replies[3]["diagnostics"][0]["code"], "function_example_failed")
        self.assertEqual(replies[2]["result"], replies[4]["result"])
        self.assertEqual(self.graph.read_bytes(), before)

    def test_inconsistent_evidence_and_out_of_scope_operations(self):
        e = self.edit
        n, = e.parameters(("n",))
        fee = e.function("fee", [n], e.binary("add", e.read(n), e.integer(-3)))
        nonlinear = e.function("product", [], e.binary("multiply", e.integer(3), e.integer(5)))
        self.save([fee, nonlinear], [(fee, [0], 3), (fee, [1], -2), (nonlinear, [], 25)])
        report = self.verify()
        self.assertEqual(self.repair(report["revision"])["diagnostics"][0]["code"], "ambiguous_literal_repair")
        self.assertEqual([c["passed"] for c in report["function_checks"]], [False, True, False])
        self.assertNotIn("literal_repairs", report)
