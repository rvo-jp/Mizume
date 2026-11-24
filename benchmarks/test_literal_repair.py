"""Check integer repair alternatives against committed, native behavior."""
import json
from pathlib import Path
import tempfile
import unittest

from api_migration import ARTIFACTS, GraphEdits, ROOT, run, submit


class LiteralRepairTests(unittest.TestCase):
    binary = ROOT / "target/release/coctra"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.graph = Path(tmp.name) / ARTIFACTS["coctra"]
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

    def apply(self, report, site, value):
        edit = {"op": "replace", "id": site, "node": {"kind": "i32", "value": value}}
        args = {"revision": report["revision"], "edits": [edit], "verify": True}
        _, out, _, _ = run([self.binary, "call", self.graph, "apply", json.dumps(args)], self.graph.parent, 15)
        return json.loads(out)

    def test_all_local_choices_including_negative_coefficient(self):
        e = self.edit
        first, second = e.integer(19), e.integer(-3)
        fn = e.function("balance", [], e.binary("subtract", first, second))
        self.save([fn], [(fn, [], 16)])
        before = self.graph.read_bytes()
        report = self.verify()
        self.assertEqual(self.graph.read_bytes(), before)
        group, = report["literal_repairs"]
        self.assertEqual(group, {"function": fn, "checked_examples": 1, "alternatives": [
            {"literal": first, "current": 19, "value": 13}, {"literal": second, "current": -3, "value": 3}]})
        for alt in group["alternatives"]:
            self.graph.write_bytes(before)
            receipt = self.apply(report, alt["literal"], alt["value"])
            self.assertEqual(len(receipt["verified_requirements"]), 1)
            self.assertNotIn("literal_repairs", self.verify())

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
        self.assertEqual(self.graph.read_bytes(), before)

    def test_inconsistent_evidence_and_out_of_scope_operations(self):
        e = self.edit
        n, = e.parameters(("n",))
        fee = e.function("fee", [n], e.binary("add", e.read(n), e.integer(-3)))
        nonlinear = e.function("product", [], e.binary("multiply", e.integer(3), e.integer(5)))
        self.save([fee, nonlinear], [(fee, [0], 3), (fee, [1], -2), (nonlinear, [], 25)])
        report = self.verify()
        self.assertEqual([c["passed"] for c in report["function_checks"]], [False, True, False])
        self.assertNotIn("literal_repairs", report)
