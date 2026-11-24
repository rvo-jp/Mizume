import json
from pathlib import Path
import tempfile
import unittest

from api_migration import ARTIFACTS, GraphEdits, ROOT, inspect_solution, run, submit
from public_migration import make_public


class FunctionExampleTests(unittest.TestCase):
    binary = ROOT / "target/release/coctra"

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.source = self.root / ARTIFACTS["coctra"]

    def tool(self, name, **args):
        code, out, err, _ = run([self.binary, "call", self.source, name, json.dumps(args)], self.root, 15)
        self.assertIn(code, (0, 1), err)
        return json.loads(out)

    def test_library_examples_and_atomic_validation(self):
        names = make_public("coctra", self.root, self.binary, 200, 200, False)
        graph, _ = inspect_solution(self.binary, self.source)
        fee = names["rates", "fee"]
        probes = ((fee, 2**31 - 1, -2**31 + 2), (names["routes", "route_0199"], 2, 204),
                  (names["routes", "reserve_0199"], 200, 1))
        edits = [{"op": "insert", "node": {"kind": "requirement", "statement": "Published example",
                                           "targets": [func], "inputs": [arg], "expected_result": wanted}}
                 for func, arg, wanted in probes]
        result = self.tool("apply", revision=graph["revision"], edits=edits, verify=True)
        self.assertNotIn("diagnostics", result)
        ids = result["verified_requirements"]
        self.assertEqual(len(ids), 3)
        saved = self.source.read_bytes()
        report, = submit(self.binary, self.source, [{"op": "verify"}])
        self.assertEqual(report["checks"], [])
        self.assertEqual(report["manual"], [])
        self.assertEqual([(r["requirement"], r["actual"], r["passed"]) for r in report["function_checks"]],
                         [(i, case[-1], True) for i, case in zip(ids, probes)])
        # Same low 8 bits as the correct answer must not pass. The old revision survives.
        request = {"revision": result["revision"], "edits": [{"op": "insert", "node": {
            **edits[0]["node"], "expected_result": probes[0][-1] + 256}}]}
        error, = self.tool("apply", **request, verify=True)["diagnostics"]
        self.assertEqual(error["code"], "function_example_failed")
        self.assertEqual(error["function_result"]["actual"], probes[0][-1])
        self.assertEqual(self.source.read_bytes(), saved)
        delivered = self.tool("deliver", revision=result["revision"], edits=[edits[0]], output="app")
        self.assertEqual(delivered["diagnostics"][0]["code"], "no_executable_requirements")
        self.assertFalse((self.root / "app").exists())
        self.assertEqual(self.source.read_bytes(), saved)
        for fields in ({"targets": []}, {"targets": [fee, fee]}, {"expected_result": False},
                       {"inputs": [True]}, {"inputs": []}, {"inputs": ["fixture"]}, {"exit_code": 0}):
            invalid = self.tool("apply", revision=result["revision"], verify=True,
                                edits=[{"op": "insert", "node": {**edits[0]["node"], **fields}}])
            self.assertIn("invalid_function_example", [d["code"] for d in invalid["diagnostics"]])
        self.assertEqual(self.source.read_bytes(), saved)

    def test_boolean_and_unfinished_unrelated_function(self):
        edits = GraphEdits()
        flag = edits.node("parameter", name="enabled", ty="bool")
        identity = edits.node("function", name="identity", params=[flag], body=edits.node("block", statements=[]),
                              result=edits.read(flag), returns="bool")
        constant = edits.function("constant", [], edits.integer(-123456))
        edits.function("unfinished", [], edits.node("hole", ty="i32"))
        edits.node("module", name="api", functions=[identity, constant], exports=[identity, constant])
        for value in (True, False, False):
            edits.node("requirement", statement="preserve flag", inputs=[value], targets=[identity],
                       expected_result=value)
        edits.node("requirement", statement="negative constant", targets=[constant], expected_result=-123456)
        edits.commit(self.binary, self.source)
        results = self.tool("verify")["function_checks"]
        self.assertEqual([c["actual"] for c in results], [True, False, False, -123456])
        self.assertIs(type(results[0]["actual"]), bool)
        self.assertTrue(all(c["passed"] for c in results))
        state, _ = inspect_solution(self.binary, self.source)
        expr = state["nodes"][str(identity)]["result"]
        invalid = self.tool("apply", revision=state["revision"], verify=True,
                            edits=[{"op": "replace", "id": expr, "node": {"kind": "hole", "ty": "bool"}}])
        self.assertEqual(invalid["diagnostics"][0]["code"], "unfilled_hole")

    def test_timed_out_call_is_isolated_from_other_inputs(self):
        edits = GraphEdits()
        flag = edits.node("parameter", name="wait", ty="bool")
        loop = edits.node("while", condition=edits.read(flag), body=edits.node("block", statements=[]))
        func = edits.node("function", name="test", params=[flag], body=edits.node("block", statements=[loop]),
                          result=edits.integer(7), returns="i32")
        edits.node("module", name="api", functions=[func], exports=[func])
        for value in (True, False):
            edits.node("requirement", statement="returns seven", targets=[func], inputs=[value], expected_result=7)
        edits.commit(self.binary, self.source)
        hung, finished = self.tool("verify")["function_checks"]
        self.assertEqual(hung["execution"], {"status": "timed_out"})
        self.assertIsNone(hung["actual"])
        self.assertFalse(hung["passed"])
        self.assertEqual(finished["actual"], 7)
        self.assertTrue(finished["passed"])

    def test_exit_and_function_requirements_verify_together(self):
        edits = GraphEdits()
        function = edits.function("entry", [], edits.integer(258))
        edits.node("module", name="api", functions=[function], exports=[function])
        edits.requests.append({"op": "set_entry", "entry": function})
        expected = edits.node("requirement", statement="function result", targets=[function], expected_result=258)
        exit_check = edits.node("requirement", statement="process exit", targets=[function], exit_code=2)
        edits.commit(self.binary, self.source)
        state, _ = inspect_solution(self.binary, self.source)
        result = self.tool("deliver", revision=state["revision"], output="app",
                           edits=[{"op": "set_entry", "entry": function}])
        self.assertEqual(result["verified_requirements"], [expected, exit_check])
        self.assertEqual(result["artifact"]["status"], "published")
        self.assertEqual(run([self.root / "app"], self.root, 3)[0], 2)
