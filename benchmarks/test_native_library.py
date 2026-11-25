"""Use a separately linked old C consumer across two Coctra library revisions."""

import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from api_migration import ARTIFACTS, GraphEdits, ROOT, inspect_solution, run, submit
from public_migration import make_public


class NativeLibraryTests(unittest.TestCase):
    binary = ROOT / "target/release/coctra"

    def call(self, graph, tool, **args):
        code, output, error, _ = run(
            [self.binary, "call", graph, tool, json.dumps(args)], graph.parent, 30)
        self.assertIn(code, (0, 1), error)
        return json.loads(output)

    def link(self, directory, name, source):
        c = directory / (name + ".c")
        c.write_text("#include <stdint.h>\n" + source)
        exe = directory / name
        code, _, error, _ = run(
            ["clang", "-std=c17", "-Wall", "-Werror", c, "-L", directory, "-lbilling",
             "-Wl,-rpath,@loader_path", "-o", exe], directory, 30)
        self.assertEqual(code, 0, error)
        return exe

    def working_edits(self, graph):
        state, _ = inspect_solution(self.binary, graph)
        return GraphEdits(state["revision"], state["next_id"])

    def test_link_once_and_load_migrated_library(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            v1, v2 = root / "v1", root / "v2"
            v1.mkdir()
            v2.mkdir()
            names = make_public("coctra", v1, self.binary, 2, 0, False)
            graph = v1 / ARTIFACTS["coctra"]
            edits = self.working_edits(graph)
            edits.node("c_export", symbol="billing_fee", function=names["rates", "fee"], arity=1)
            edits.commit(self.binary, graph)
            output = "libbilling.dylib"
            build = {"artifact": "dylib", "output": output}
            header = {"artifact":"c_header", "output":"billing.h"}
            self.assertNotIn("diagnostics", self.call(graph, "build", **build))
            self.assertNotIn("diagnostics", self.call(graph, "build", **header))

            old = self.link(v1, "old", """
                #include "billing.h"
                int main(void) {
                    return !(billing_fee(0) == 3 && billing_fee(INT32_MAX) == INT32_MIN + 2);
                }""")
            self.assertEqual(run([old], v1, 3)[0], 0)
            self.assertIn("@rpath/libbilling.dylib", run(["otool", "-L", old], v1, 3)[1])
            old_hash = hashlib.sha256(old.read_bytes()).digest()
            graph = Path(shutil.copyfile(graph, v2 / graph.name))
            state, _ = inspect_solution(self.binary, graph)
            receipt = self.call(graph, "apply", revision=state["revision"], edits=[{
                "op": "introduce_variant", "function": {"module": "rates", "name": "fee"},
                "literal": {"value": 3}, "name": "delta", "variant": "adjustable",
                "caller_modules": ["routes"]}])
            self.assertEqual(receipt["verified_migration"]["migrated_calls"], 2)
            variant = receipt["verified_migration"]["variant"]
            result = self.call(graph, "apply", revision=receipt["revision"], edits=[{
                "op": "insert", "node": {"kind": "c_export", "symbol": "billing_adjustable",
                                         "function": variant, "arity": 2}}])
            self.assertNotIn("diagnostics", result)
            submit(self.binary, graph, [{"op": "compile", "artifact": "dylib", "output": str(v2 / output)}])
            self.assertEqual(self.call(graph, "build", **build)["diagnostics"][0]["code"], "output_exists")
            self.assertNotIn("diagnostics", self.call(graph, "build", **header))
            self.assertEqual(self.call(graph, "build", **header)["diagnostics"][0]["code"], "output_exists")

            new = self.link(v2, "new", """
                #include "billing.h"
                int main(void) {
                    return !(billing_fee(-4) == -1 && billing_adjustable(INT32_MIN, -1) == INT32_MAX);
                }""")
            copied = Path(shutil.copy2(old, v2 / old.name))
            self.assertEqual(hashlib.sha256(copied.read_bytes()).digest(), old_hash)
            (v1 / output).rename(v1 / "unused.dylib")
            for exe in (new, copied):
                self.assertEqual(run([exe], v2, 3)[0], 0)
            code, symbols, error, _ = run(["nm", "-gjU", v2 / output], v2, 3)
            self.assertEqual(code, 0, error)
            self.assertEqual(set(symbols.splitlines()), {"_billing_fee", "_billing_adjustable"})

    def test_invalid_bindings_and_transitive_effects(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            names = make_public("coctra", root, self.binary, 2, 0, False)
            graph = root / ARTIFACTS["coctra"]
            state, _ = inspect_solution(self.binary, graph)
            fee = names["rates", "fee"]
            route = names["routes", "route_0000"]
            binding = {"kind": "c_export", "symbol": "price", "function": route, "arity": 1}

            def bind(nodes):
                return self.call(graph, "apply", revision=state["revision"],
                                 edits=[{"op": "insert", "node": node} for node in nodes])

            for nodes, code in (([{**binding, "symbol": "bad.name"}], "invalid_c_symbol"),
                                ([{**binding, "arity": 2}], "invalid_c_export"),
                                ([{**binding, "function": 0}], "invalid_c_export"),
                                ([binding, binding], "invalid_c_symbol")):
                self.assertIn(code, [d["code"] for d in bind(nodes)["diagnostics"]])
            edits = self.working_edits(graph)
            edits.node(**binding)
            array = edits.node("array", name="local", ty="i32", elements=[edits.integer(0)])
            block = state["nodes"][str(fee)]["body"]
            edits.requests.append({"op": "replace", "id": block,
                                   "node": {"kind": "block", "statements": [array]}})
            edits.commit(self.binary, graph)
            result = self.call(graph, "build", artifact="dylib", output="libeffects.dylib")
            self.assertEqual(result["diagnostics"][0]["code"], "unsupported_library_effect")
            self.assertFalse((root / "libeffects.dylib").exists())

    def test_persisted_signature_and_reachable_holes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            graph = root / ARTIFACTS["coctra"]
            edits = GraphEdits()
            literal = edits.integer(7)
            price = edits.function("price", [], literal)
            hole = edits.node("hole", ty="i32")
            edits.function("unfinished", [], hole)
            edits.node("module", name="rates", functions=[price], exports=[price])
            binding = edits.node("c_export", symbol="price", arity=0, function=price)
            edits.commit(self.binary, graph)
            self.assertNotIn("diagnostics", self.call(graph, "build", artifact="dylib", output="first.dylib"))

            state, _ = inspect_solution(self.binary, graph)
            price_node = state["nodes"][str(price)]
            for changes in ([
                {"op": "insert", "node": {"kind": "parameter", "name": "n", "ty": "i32"}},
                {"op": "replace", "id": price, "node": {**price_node, "params": [state["next_id"]]}},
            ], [
                {"op": "replace", "id": literal, "node": {"kind": "bool", "value": True}},
                {"op": "replace", "id": price, "node": {**price_node, "returns": "bool"}},
            ]):
                rejected = self.call(graph, "apply", revision=state["revision"], edits=changes)
                self.assertIn("invalid_c_export", [d["code"] for d in rejected["diagnostics"]])
            self.assertEqual(inspect_solution(self.binary, graph)[0], state)
            changed = self.call(graph, "apply", revision=state["revision"], edits=[
                {"op": "replace", "id": literal, "node": {"kind": "hole", "ty": "i32"}}])
            self.assertNotIn("diagnostics", changed)
            failure = self.call(graph, "build", artifact="dylib", output="next.dylib")
            self.assertEqual(failure["diagnostics"][0]["code"], "unfilled_hole")
            self.assertFalse((root / "next.dylib").exists())
            self.assertNotIn("diagnostics",self.call(graph,"build",artifact="c_header",output="price.h"))
            self.assertIn("int32_t price(void);",(root/"price.h").read_text())
            state, _ = inspect_solution(self.binary, graph)
            incompatible = {**state["nodes"][str(binding)],"symbol":"class"}
            renamed = self.call(graph,"apply",revision=state["revision"],edits=[
                {"op":"replace","id":binding,"node":incompatible}])
            self.assertNotIn("diagnostics",renamed)
            header = self.call(graph,"build",artifact="c_header",output="invalid.h")
            self.assertEqual(header["diagnostics"][0]["code"],"invalid_c_header")
            self.assertFalse((root/"invalid.h").exists())

class WordOperationsTests(unittest.TestCase):
    def test_full_width_results_with_variable_and_negative_counts(self):
        with tempfile.TemporaryDirectory() as temp:
            project = Path(temp)
            binary = ROOT / "target/release/coctra"
            graph = project / ARTIFACTS["coctra"]
            edits = GraphEdits()
            values = [-2147483648, -1, 0, 0x13579bdf]
            counts = [-2147483648, -33, -1, 0, 1, 31, 32, 33, 2147483647]
            mask = 2**32 - 1
            targets = []
            for operator in ("bit_xor", "rotate_left", "logical_shift_right"):
                left, right = edits.parameters(("bits", "count"))
                target = edits.function(operator, [left, right], edits.binary(operator, edits.read(left), edits.read(right)))
                targets.append(target)
                for value in values:
                    word = value & mask
                    for count in counts:
                        n = count % 32
                        if operator == "bit_xor":
                            answer = word ^ (count & mask)
                        elif operator == "rotate_left":
                            answer = ((word << n) | (word >> (32-n))) & mask
                        else:
                            answer = word >> n
                        edits.node("requirement", statement="word result", targets=[target], inputs=[value, count],
                                   expected_result=answer if answer < 2**31 else answer - 2**32)
            edits.node("module", name="bits", functions=targets, exports=targets)
            edits.commit(binary, graph)
            report, = submit(binary, graph, [{"op":"verify"}])
            self.assertEqual(len(report["function_checks"]), len(targets)*len(values)*len(counts))
            self.assertTrue(all(c["passed"] for c in report["function_checks"]))
