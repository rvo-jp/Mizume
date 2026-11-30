import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from benchmarks.migration.api_migration import ARTIFACTS
from benchmarks.support import GraphEdits, inspect_solution, regression_binary, rpc_requests, run, submit
from benchmarks.migration.public_migration import make_public


class FunctionExampleTests(unittest.TestCase):
    binary = regression_binary()

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.source = self.root / ARTIFACTS["mizume"]

    def tool(self, name, **args):
        code, out, err, _ = run([self.binary, "call", self.source, name, json.dumps(args)], self.root, 15)
        self.assertIn(code, (0, 1), err)
        return json.loads(out)

    def mcp(self, calls):
        code, out, err, _ = run([self.binary, "mcp", self.source], self.root, 30, rpc_requests(calls).decode())
        self.assertEqual(code, 0, err)
        replies = list(map(json.loads,out.splitlines()))
        self.assertEqual([row["id"] for row in replies], list(range(1, len(calls)+2)))
        return [json.loads(row["result"]["content"][0]["text"]) for row in replies[1:]]

    def test_library_examples_and_atomic_validation(self):
        names = make_public("mizume", self.root, self.binary, 200, 200, False)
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

    def test_scoped_substitution_reaches_transitive_calls_and_preserves_production(self):
        e = GraphEdits()
        def constant(name, value):
            return e.function(name, [], e.integer(value))
        original, double, other_double = (constant(name, value) for name, value in (
            ("charge", 3), ("first_double", -37), ("second_double", 258)))
        inner_call = e.node("call", function=original, args=[])
        inner = e.function("inner", [], inner_call)
        subject = e.function("public_client", [], e.node("call", function=inner, args=[]))
        e.node("module", name="billing", functions=[subject, original, inner], exports=[subject, original])
        e.node("module", name="fixtures", functions=[double, other_double], exports=[])
        req = {"kind":"requirement", "targets":[subject], "statement":"check caller dependency"}
        contexts = [({"function": original, "replacement": double}, -37), (None, 3),
                    ({"function": original, "replacement": other_double}, 258)]
        for substitute, value in contexts:
            e.node(**req, expected_result=value, **({"substitute":substitute} if substitute else {}))
        e.node(**req, exit_code=3)
        wrong_param, = e.parameters(("value",))
        wrong = e.function("wrong", [wrong_param], e.read(wrong_param))
        e.requests.append({"op":"set_entry", "entry":subject})
        e.commit(self.binary, self.source)
        revision = self.tool("overview")["revision"]
        snapshot = self.source.read_bytes()
        for sub, value in (({"function": original, "replacement": wrong}, -1),
                           ({"function": original, "replacement": original}, 3),
                           ({"function": subject, "replacement": double}, -37),
                           ({"function": original, "replacement": 99999}, -37),
                           ({"function": original, "replacement": double}, None)):
            node = {**req, "substitute":sub}
            if value is not None:
                node["expected_result"] = value
            failure = self.tool("apply", revision=revision, edits=[{"op":"insert","node":node}])
            self.assertIn("invalid_example_substitution", [d["code"] for d in failure["diagnostics"]])
        report = self.tool("verify")
        self.assertTrue(report["checks"][0]["passed"])
        self.assertEqual([(c.get("substitute"), c["actual"]) for c in report["function_checks"]], contexts)
        self.assertTrue(all(c["passed"] for c in report["function_checks"]))
        # Inline the ordinary result. Production remains correct, both dependency examples must fail.
        change = {"op":"replace", "id":inner_call, "node":{"kind":"i32", "value":3}}
        refused = self.tool("apply", revision=revision, edits=[change], verify=True)
        self.assertEqual([(d["function_result"]["substitute"], d["function_result"]["actual"])
                          for d in refused["diagnostics"]], [(s, 3) for s, _ in contexts if s])
        self.assertEqual(self.source.read_bytes(), snapshot)
        self.assertNotIn("diagnostics", self.tool("build", output="unchanged"))
        self.assertEqual(run([self.root/"unchanged"], self.root, 3)[0], 3)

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

    def test_derives_a_verified_example_without_transferring_bytes(self):
        e = GraphEdits()

        def first_byte(buffer):
            return e.node("view_byte", view=e.read(buffer), index=e.node("size", value=0))

        buffer = e.node("parameter", name="buffer", ty="byte_view")
        primary = e.function("first", [buffer], first_byte(buffer))
        amount, = e.parameters(("amount",))
        shared = e.node("parameter", name="bytes", ty="byte_view")
        alternate = e.function("shifted", [amount, shared], e.binary("add", e.read(amount), first_byte(shared)))
        e.node("module", name="api", functions=[primary, alternate], exports=[primary, alternate])
        payload = [23, 255] * 4096
        source = e.node("requirement", retained=True, statement="first byte in a saved buffer",
                        targets=[primary], inputs=[payload], expected_result=23)
        e.commit(self.binary, self.source)
        before = self.source.read_bytes()

        projection = self.tool("nodes", ids=[source], file_sizes_only=True)
        record = projection["nodes"][0]["node"]
        self.assertEqual(record["inputs"], [{"byte_count":len(payload)}])
        self.assertEqual(record["expected_result"], 23)
        self.assertTrue(record["retained"])
        self.assertEqual(self.tool("nodes", ids=[source])["nodes"][0]["node"]["inputs"][0], payload)

        edit = dict(op="derive_example", from_requirement=source, function=alternate,
                    statement="same first byte with a different argument order", retained=True,
                    inputs=[4, {"from_input":0}], expected_result=27)
        invalid = self.tool("apply", revision=1, edits=[dict(edit, inputs=[4, {"from_input":1}])])
        self.assertEqual(invalid["diagnostics"][0]["code"], "invalid_example_input")
        self.assertEqual(self.source.read_bytes(), before)
        wrong_type = self.tool("apply", revision=1, verify=True, edits=[dict(edit, inputs=[{"from_input":0}, 4])])
        self.assertEqual(wrong_type["diagnostics"][0]["code"], "invalid_function_example")
        self.assertEqual(self.source.read_bytes(), before)

        applied = self.tool("apply", revision=1, verify=True, edits=[edit])
        example = applied["inserted"][0]["id"]
        self.assertEqual(applied["verified_requirements"], [source, example])
        final = self.tool("verify")["function_checks"]
        self.assertEqual([(row["requirement"], row["actual"]) for row in final], [(source, 23), (example, 27)])
        inventory = json.loads(self.source.read_bytes())["byte_fixtures"]
        self.assertEqual(len(inventory["content"]), 1)
        self.assertEqual([row[0]["index"] for row in inventory["requirements"].values()], [0, 1])

    def test_reuse_tracks_transitive_calls_substitution_and_failed_edits(self):
        e = GraphEdits()
        literal = e.integer(5)
        dep = e.function("dep", [], literal)
        standin_value = e.integer(7)
        standin = e.function("standin", [], standin_value)
        target = e.function("target", [], e.node("call", function=dep, args=[]))
        other = e.function("other", [], e.integer(4))
        all_functions = [dep, standin, target, other]
        e.node("module", name="library", functions=all_functions, exports=all_functions)
        ordinary = dict(kind="requirement", statement="original result", targets=[target], expected_result=5)
        replacement = dict(kind="requirement", statement="result with a substitute", targets=[target],
                           expected_result=7, substitute={"function":dep,"replacement":standin})
        plain, substitution = [e.node(**row) for row in (ordinary, replacement)]
        independent = e.node("requirement", statement="independent result", targets=[other], expected_result=4)
        e.commit(self.binary, self.source)
        opts = dict(verify=True, reuse=True)
        verify = ("verify", {"reuse":True})
        edit = ("apply", dict(revision=1, **opts, edits=[
            dict(op="replace", id=standin_value, node={"kind":"i32","value":8}),
            dict(op="replace", id=substitution, node=dict(replacement, expected_result=8)),
        ]))
        invalid = ("apply", dict(revision=2, **opts, edits=[
            dict(op="replace", id=literal, node={"kind":"i32","value":0}),
        ]))
        invalid_substitute = ("apply", dict(revision=1, **opts, edits=[
            dict(op="replace", id=standin_value, node={"kind":"i32","value":0}),
        ]))
        cold, rejected_substitute, changed, warm, failed, after_failure, fresh = self.mcp([
            verify, invalid_substitute, edit, verify, invalid, verify, ("verify", {}),
        ])
        self.assertEqual(cold["reused_function_checks"], 0)
        self.assertTrue(any(row["code"] == "function_example_failed" and row["node"]==substitution
                            for row in rejected_substitute["diagnostics"]))
        self.assertEqual(changed.get("reused_function_checks"), 2, changed)
        self.assertEqual(changed["verified_requirements"], [plain, substitution, independent])
        self.assertEqual(warm["reused_function_checks"], 3)
        self.assertTrue(any(row["code"] == "function_example_failed" and row["node"]==plain
                            for row in failed["diagnostics"]))
        self.assertEqual(warm, after_failure)
        self.assertEqual(after_failure["function_checks"], fresh["function_checks"])
        self.assertEqual([row["actual"] for row in fresh["function_checks"]], [5, 8, 4])
        self.assertEqual(self.mcp([verify])[0]["reused_function_checks"], 0)

    def test_timed_out_call_is_isolated_from_other_inputs(self):
        edits = GraphEdits()
        flag = edits.node("parameter", name="finish", ty="i32")
        # The test driver sorts inputs. Put the hang first so a successful
        # later input has to run independently when the batch cannot finish.
        condition = edits.binary("equal", edits.read(flag), edits.integer(0))
        loop = edits.node("while", condition=condition, body=edits.node("block", statements=[]))
        func = edits.node("function", name="test", params=[flag], body=edits.node("block", statements=[loop]),
                          result=edits.integer(7), returns="i32")
        edits.node("module", name="api", functions=[func], exports=[func])
        for value in (0, 1):
            edits.node("requirement", statement="returns seven", targets=[func], inputs=[value], expected_result=7)
        edits.commit(self.binary, self.source)
        request = ("verify", {"reuse":True})
        # The batch and isolated retries must fit inside the transport deadline.
        with patch.dict(os.environ, {"MIZUME_NATIVE_TIMEOUT_MS": "2000"}):
            first, second = self.mcp([request, request])
        self.assertEqual(first["reused_function_checks"], 0)
        self.assertEqual(second["reused_function_checks"], 1)
        self.assertEqual(first["function_checks"], second["function_checks"])
        hung, finished = second["function_checks"]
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
