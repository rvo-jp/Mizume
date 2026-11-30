"""Exercise defined arithmetic and lazy fallbacks at native execution boundaries."""

import os
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest

from benchmarks.recovery.history_recovery_trials import git
from benchmarks.support import GraphEdits, call, regression_binary


class IntegerDivisionTests(unittest.TestCase):
    def test_selects_fallback_for_invalid_signed_and_unsigned_operations(self):
        with TemporaryDirectory() as temporary:
            graph = Path(temporary) / "division.spg.json"
            edits = GraphEdits()
            node = edits.node
            functions = []
            for ty, pairs in (
                ("i32", ((-7, 3), (7, -3), (-7, -3), (7, 0), (0, 3),
                         (-(2**31), -1), (-(2**31), 1), (-(2**31), 2**31 - 1))),
                ("size", ((2**64 - 1, 1), (2**64 - 1, 3), (2**64 - 1, 2**63 + 1), (2**63, 2**64 - 1),
                          (0, 1), (0, 0), (2**64 - 1, 0))),
            ):
                fallback = -73 if ty == "i32" else 73

                def wire(number):
                    if ty == "i32":
                        return number
                    return {"size": str(number) if number >= 2**53 else number}

                dividend, divisor = [node("parameter", name=name, ty=ty)
                                     for name in ("dividend", "divisor")]
                quotient, remainder = [node("record_field", name=name, ty=ty)
                                       for name in ("quotient", "remainder")]
                record = node("record_type", name=ty + "_pair", fields=[quotient, remainder])
                fields = [{
                    "field": field,
                    "value": node("integer_division", operation=operation,
                                  dividend=edits.read(dividend), divisor=edits.read(divisor),
                                  otherwise=node(ty, value=fallback), ty=ty),
                } for field, operation in ((quotient, "quotient"), (remainder, "remainder"))]
                function = node("function", name=ty + "_divide", params=[dividend, divisor],
                                body=node("block", statements=[]), returns={"record": record},
                                result=node("record_value", record=record, fields=fields))
                functions.append(function)
                for left, right in pairs:
                    invalid = right == 0 or (ty == "i32" and left == -(2**31) and right == -1)
                    if invalid:
                        whole = remaining = fallback
                    else:
                        whole = abs(left) // abs(right)
                        if (left < 0) != (right < 0):
                            whole = -whole
                        remaining = left - whole * right
                    node("requirement", statement="Return an exact integer result or the selected fallback",
                         targets=[function], retained=True, inputs=[wire(left), wire(right)],
                         expected_result={"record": record, "fields": {
                             str(quotient): wire(whole), str(remainder): wire(remaining),
                         }})
            node("module", name="arithmetic", functions=functions, exports=functions)
            binary = regression_binary()
            edits.commit(binary, graph)
            reply, result = call(binary, graph, "verify", {"strict": True, "summary": True})
            self.assertFalse(reply["isError"], result)
            self.assertEqual(result["native_checks"], 15)

    def test_only_evaluates_the_fallback_on_an_invalid_division(self):
        with TemporaryDirectory() as temporary:
            graph = Path(temporary) / "lazy.spg.json"
            edits = GraphEdits()
            node = edits.node
            source = node("parameter", name="source", ty="path")
            divisor = node("parameter", name="divisor", ty="i32")
            status = node("let", name="status", ty="i32", value=edits.integer(0))
            state = node("parameter", name="state", ty="i32")
            byte = node("parameter", name="byte", ty="i32")
            missing = node("fold_file", path=edits.read(source), max_buffer_bytes=4096, status=status,
                           initial=edits.integer(0), state=state, byte=byte, update=edits.read(state))
            divide = node("integer_division", operation="quotient", ty="i32", dividend=edits.integer(8),
                          divisor=edits.read(divisor), otherwise=missing)
            entry = node("function", name="run", params=[source, divisor], returns="i32",
                         body=node("block", statements=[status, node("discard", value=divide)]),
                         result=edits.read(status))
            edits.requests.append({"op": "set_entry", "entry": entry})
            node("command_line", entry=entry, help="Usage: divide FILE DIVISOR\n")
            for argument, status_code in (("2", 0), ("0", 74)):
                node("requirement", targets=[entry], retained=True,
                     statement="Only the fallback consults the source file",
                     argv=["missing.txt", argument], exit_code=status_code,
                     files={"expect": {"missing.txt": None}}, streams={"stdout": "", "stderr": ""})
            binary = regression_binary()
            edits.commit(binary, graph)
            reply, result = call(binary, graph, "deliver", {"revision": 1, "edits": [], "output": "divide"})
            self.assertFalse(reply["isError"], result)
            self.assertEqual(len(result["verified_requirements"]), 2)

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
    def test_result_proof_uses_the_same_division_semantics_as_native_code(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            graph = root / "division-proof.spg.json"
            edits = GraphEdits()
            node = edits.node
            parameter = node("parameter", name="input", ty="size")
            value = edits.read(parameter)
            function = node("function", name="identity", params=[parameter], returns="size",
                            body=node("block", statements=[]), result=value)
            node("module", name="identity", functions=[function], exports=[function])
            binary = regression_binary()
            edits.commit(binary, graph)
            git(root, "init", "--quiet")
            git(root, "add", graph.name)
            git(root, "commit", "--quiet", "-m", "Approve identity")
            reference = git(root, "rev-parse", "HEAD").decode().strip()
            dividend, divisor, fallback = range(edits.next_id, edits.next_id + 3)
            change = {"kind": "integer_division", "operation": "quotient", "ty": "size",
                      "dividend": dividend, "divisor": divisor, "otherwise": fallback}
            reply, result = call(binary, graph, "apply", {"revision": 1, "verify": True, "edits": [
                {"op": "insert", "node": {"kind": "read", "binding": parameter}},
                {"op": "insert", "node": {"kind": "size", "value": 1}},
                {"op": "insert", "node": {"kind": "size", "value": 0}},
                {"op": "replace", "id": value, "node": change},
                {"op": "insert", "node": {"kind": "requirement", "statement": "Preserve the result for all inputs",
                                         "targets": [function], "retained": True,
                                         "preserve_result_from": reference}},
            ]})
            self.assertFalse(reply["isError"], result)
            self.assertEqual(result["verified_result_equivalence"], [fallback + 1])
            before = graph.read_bytes()
            reply, result = call(binary, graph, "apply", {"revision": 2, "verify": True, "edits": [
                {"op": "replace", "id": value, "node": change | {"operation": "remainder"}},
            ]})
            self.assertTrue(reply["isError"], result)
            diagnostic, = result["diagnostics"]
            self.assertEqual(diagnostic["code"], "result_equivalence_failed")
            mismatch = diagnostic["result_equivalence"]
            self.assertEqual(mismatch["candidate_result"], {"size": 0})
            self.assertNotEqual(mismatch["baseline_result"], mismatch["candidate_result"])
            self.assertEqual(graph.read_bytes(), before)
