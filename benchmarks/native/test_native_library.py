"""Use a separately linked old C consumer across two Mizume library revisions."""

import ctypes
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from benchmarks.migration.api_migration import ARTIFACTS
from benchmarks.support import GraphEdits, git, inspect_solution, regression_binary, run, submit
from benchmarks.migration.public_migration import make_public
from benchmarks.native.native_format import (
    DYNAMIC_RPATH, LINUX, SHARED_COMPILER_OPTIONS, exported_symbols, library_dependencies, library_name, loader_name,
)


class NativeLibraryTests(unittest.TestCase):
    binary = regression_binary()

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
             DYNAMIC_RPATH, "-o", exe], directory, 30)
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
            names = make_public("mizume", v1, self.binary, 2, 0, False)
            graph = v1 / ARTIFACTS["mizume"]
            edits = self.working_edits(graph)
            edits.node("c_export", symbol="billing_fee", function=names["rates", "fee"], arity=1)
            edits.commit(self.binary, graph)
            output = library_name("libbilling")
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
            self.assertIn(loader_name(output), library_dependencies(old))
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
            (v1 / output).rename(v1 / library_name("unused"))
            for exe in (new, copied):
                self.assertEqual(run([exe], v2, 3)[0], 0)
            self.assertEqual(exported_symbols(v2 / output), {"billing_fee", "billing_adjustable"})

    def test_published_libraries_read_empty_and_binary_literals(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            graph = root / "constant.spg.json"
            edits = GraphEdits()
            mode = edits.node("parameter", name="mode", ty="i32")
            index = edits.node("parameter", name="index", ty="i32")
            use_empty = edits.binary("equal", edits.read(mode), edits.integer(0))
            data = bytes([0, 255, 34, 92, 65, 17, 13, 209])
            read_words = []
            for payload in ([], list(data)):
                view = edits.node("byte_view_literal", bytes=payload)
                offset = edits.node("size_from_u32", value=edits.read(index))
                read_words.append(edits.node("view_u32_le", view=view, index=offset, on_short=-37))
            value = edits.node("if_value", condition=use_empty, returns="i32",
                               when_true=read_words[0], when_false=read_words[1])
            fn = edits.function("literal_word", [mode, index], value)
            edits.node("module", name="constants", functions=[fn], exports=[fn])
            export = edits.node("c_export", symbol="literal_word", function=fn, arity=2)
            cases = [(0, 0, -37), (1, 0, int.from_bytes(data[:4], "little", signed=True)),
                     (1, 4, int.from_bytes(data[4:], "little", signed=True)), (1, 5, -37)]
            for mode, index, result in cases:
                edits.node("requirement", targets=[export], retained=True, inputs=[mode, index],
                           expected_result=result, statement="Read binary constant through the C entry")
            edits.commit(self.binary, graph)
            output = library_name("libconstant")
            for artifact, filename in (("dylib", output), ("static_archive", "libconstant.a")):
                receipt = self.call(graph, "deliver", revision=1, edits=[], output=filename,
                                    artifact=artifact, receipt="summary")
                self.assertEqual(receipt.get("verified_requirements_count"), len(cases), receipt)

            library = ctypes.CDLL(str(root / output))
            self.assertEqual(exported_symbols(root / output), {"literal_word"})
            library.literal_word.argtypes = [ctypes.c_int32, ctypes.c_int32]
            library.literal_word.restype = ctypes.c_int32
            for mode, index, result in cases:
                self.assertEqual(library.literal_word(mode, index), result)
            header = self.call(graph, "build", artifact="c_header", output="constant.h")
            self.assertNotIn("diagnostics", header)
            client = root / "client.c"
            mismatches = " || ".join(f"literal_word({mode}, {index}) != {result}"
                                     for mode, index, result in cases)
            client.write_text('#include "constant.h"\n'
                              f'int main(void) {{ return {mismatches}; }}\n')
            binary = root / "client"
            status, _, error, _ = run(["clang", "-std=c17", "-Wall", "-Werror", client,
                                      root / "libconstant.a", "-o", binary], root, 30)
            self.assertEqual(status, 0, error)
            self.assertEqual(run([binary], root, 3)[0], 0)

    def test_invalid_bindings_and_transitive_effects(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            names = make_public("mizume", root, self.binary, 2, 0, False)
            graph = root / ARTIFACTS["mizume"]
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
            result = self.call(graph, "build", artifact="dylib", output=library_name("libeffects"))
            self.assertEqual(result["diagnostics"][0]["code"], "unsupported_library_effect")
            self.assertFalse((root / library_name("libeffects")).exists())

    def test_persisted_signature_and_reachable_holes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            graph = root / ARTIFACTS["mizume"]
            edits = GraphEdits()
            literal = edits.integer(7)
            price = edits.function("price", [], literal)
            hole = edits.node("hole", ty="i32")
            edits.function("unfinished", [], hole)
            edits.node("module", name="rates", functions=[price], exports=[price])
            binding = edits.node("c_export", symbol="price", arity=0, function=price)
            edits.commit(self.binary, graph)
            self.assertNotIn("diagnostics", self.call(graph, "build", artifact="dylib", output=library_name("first")))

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
            failure = self.call(graph, "build", artifact="dylib", output=library_name("next"))
            self.assertEqual(failure["diagnostics"][0]["code"], "unfilled_hole")
            self.assertFalse((root / library_name("next")).exists())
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

    def test_c_examples_replay_by_symbol_on_a_separate_library(self):
        with tempfile.TemporaryDirectory(prefix="mizume ABI examples ") as temp:
            root = Path(temp).resolve()
            graph = root / ARTIFACTS["mizume"]
            e = GraphEdits()
            source = e.node("parameter",name="source",ty="byte_view")
            destination = e.node("parameter",name="destination",ty="byte_output")
            read = e.node("view_byte",view=e.read(source),index=e.node("size",value=0))
            write = e.node("view_write_byte",view=e.read(destination),index=e.node("size",value=0),value=read)
            checked = e.node("let",name="written",ty="bool",value=write)
            function = e.node("function",name="copy_first",params=[source,destination],returns="size",
                              body=e.node("block",statements=[checked]),result=e.node("view_len",view=e.read(source)))
            e.node("module",name="api",functions=[function],exports=[function])
            declaration = dict(kind="c_export",symbol="copy_first",function=function,
                               signature=dict(params=["const_bytes","mutable_bytes"],returns="size"))
            boundary = e.node(**declaration)
            inputs = [[255,8],{"output":{"initial":[0,7],"expected":[255,7]}}]
            example = dict(kind="requirement",statement="Preserve the C buffer contract",targets=[boundary],
                           inputs=inputs,expected_result={"size":2},retained=True)
            requirement = e.node(**example)
            empty = e.node("requirement",statement="Allow empty buffers",targets=[boundary],retained=True,
                           inputs=[[],{"output":{"initial":[],"expected":[]}}],expected_result={"size":0})
            internal = e.node("requirement",statement="Check the graph route too",targets=[function],
                              inputs=inputs,expected_result={"size":2})
            e.commit(self.binary,graph)
            base = graph.with_name("base.spg.json")
            base.write_bytes(graph.read_bytes())
            report = self.call(graph,"verify")
            self.assertTrue(all(row["passed"] for row in report["function_checks"]),report)
            self.assertEqual([row.get("c_export") for row in report["function_checks"]],[boundary,boundary,None])
            self.assertTrue(all(row["function"] == function for row in report["function_checks"]))
            self.assertEqual(report["function_checks"][0]["outputs"],[{"argument":1,"bytes":2}])

            # The replacement has a new graph ID, but the old C name is the same.
            replacement = e.next_id
            state = json.loads(base.read_bytes())["nodes"]
            args = [{"op":"remove","id":boundary},{"op":"insert","node":declaration}]
            for identifier in (requirement,empty):
                args.extend([{"op":"set_requirement_retained","id":identifier,"retained":False},
                             {"op":"replace","id":identifier,"node":{**state[str(identifier)],"targets":[replacement]}}])
            accepted = self.call(graph,"apply",revision=1,edits=args,verify=True)
            self.assertEqual(accepted.get("verified_requirements"),[requirement,empty,internal],accepted)
            compare = dict(base=base.name,section="prior_summary",example_scope="affected",compare_baseline=True)
            retained = self.call(graph,"review",**compare)
            self.assertEqual(retained["baseline_comparison"]["passes_in_both"],2)

            moved = self.call(graph,"apply",revision=2,verify=True,edits=[
                dict(op="replace",id=replacement,node=dict(declaration,symbol="new_copy"))])
            self.assertNotIn("diagnostics",moved)
            lost = self.call(graph,"review",**compare)
            self.assertEqual(lost["baseline_comparison"]["candidate_unchecked"],2)
            self.assertEqual({item["reason"] for item in lost["items"]},{"missing_c_boundary"})
            report = self.call(graph,"review",base=base.name,section="preservation")
            self.assertEqual(report["preservation"]["status"],"failed")
            self.assertEqual(report["preservation"]["c_abi"]["removed_symbols"],1)

    def test_counted_c_results_preserve_old_physical_output_slots(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            graph = root / ARTIFACTS["mizume"]
            e = GraphEdits()
            status = e.node("record_field", name="status", ty="i32")
            consumed = e.node("record_field", name="consumed", ty="size")
            written = e.node("record_field", name="written", ty="size")
            record = e.node("record_type", name="Report", fields=[written, status, consumed])
            source = e.node("parameter", name="input", ty="byte_view")
            flag = e.node("parameter", name="flag", ty="i32")
            destination = e.node("parameter", name="output", ty="byte_output")
            read = e.node("view_byte", view=e.read(source), index=e.node("size", value=0))
            write = e.node("view_write_byte", view=e.read(destination), index=e.node("size", value=0), value=read)
            operation = e.node("let", name="written", ty="bool", value=write)
            consumed_value = e.node("view_len", view=e.read(source))
            written_value = e.node("size", value="4294967301")
            fields = [
                {"field":status, "value":e.read(flag)},
                {"field":consumed, "value":consumed_value},
                {"field":written, "value":written_value},
            ]
            result = e.node("record_value", record=record, fields=fields)
            implementation = e.node("function", name="inspect", params=[source,flag,destination],
                                    returns={"record":record}, result=result,
                                    body=e.node("block",statements=[operation]))
            scalar_source = e.node("parameter",name="input",ty="byte_view")
            scalar_flag = e.node("parameter",name="flag",ty="i32")
            scalar_output = e.node("parameter",name="output",ty="byte_output")
            scalar = e.function("scalar", [scalar_source,scalar_flag,scalar_output], e.read(scalar_flag))
            exports = [implementation,scalar]
            e.node("module", name="api", functions=exports, exports=exports)
            signature = {"params":["const_u8_bytes","i32","mutable_u8_bytes"], "returns":"i32"}
            lengths = [{"parameter":0, "field":consumed}, {"parameter":2, "field":written}]
            result_binding = {"record":record, "returned":status, "lengths":lengths}
            declaration = dict(kind="c_export", function=implementation, symbol="inspect", signature=signature,
                               result=result_binding)
            boundary = e.node(**declaration)
            expected = {"record":record, "fields":{
                str(status):-9, str(consumed):{"size":3}, str(written):{"size":4294967301},
            }}
            inputs = [[97,101,103], -9, {"output":{"initial":[0,7],"expected":[97,7]}}]
            example = e.node("requirement", statement="Keep both C size outputs", targets=[boundary],
                             retained=True, inputs=inputs, expected_result=expected)
            e.commit(self.binary, graph)
            git(root, "init", "--quiet")
            git(root, "add", "--", graph.name)
            git(root, "commit", "--quiet", "-m", "Approve the native API")
            approval = git(root, "rev-parse", "HEAD").stdout.strip()
            base = graph.with_name("base.spg.json")
            base.write_bytes(graph.read_bytes())
            verified = self.call(graph,"verify")
            self.assertNotIn("diagnostics", verified)
            outputs = verified["function_checks"]
            self.assertEqual([(row["passed"],row["actual"]) for row in outputs], [(True,expected)])
            self.assertEqual(outputs[0]["outputs"], [{"argument":2,"bytes":2}])
            self.assertNotIn("diagnostics", self.call(graph,"build",artifact="c_header",output="billing.h"))
            self.assertIn("int32_t inspect(const uint8_t *, size_t *, int32_t, uint8_t *, size_t *);",
                          (root / "billing.h").read_text())
            build = {"artifact":"dylib","output":library_name("libbilling")}
            self.assertNotIn("diagnostics", self.call(graph,"build",**build))
            executable = self.link(root, "client", """
                #include "billing.h"
                int main(void) {
                    const uint8_t input[3] = {97,101,103};
                    uint8_t output[4] = {33,0,7,44};
                    size_t consumed = 3, written = 2;
                    int32_t status = inspect(input, &consumed, -9, output+1, &written);
                    return !(status == -9 && consumed == 3 && written == UINT64_C(4294967301)
                        && output[0] == 33 && output[1] == 97 && output[2] == 7 && output[3] == 44);
                }""")
            self.assertEqual(run([executable], root, 3)[0], 0)
            (root / build["output"]).rename(root / library_name("original"))

            swapped = dict(result_binding, lengths=[{"parameter":0,"field":written},{"parameter":2,"field":consumed}])
            edits = [dict(op="replace",id=boundary,node=dict(declaration,result=swapped))]
            refused = self.call(graph,"deliver",revision=1,edits=edits,artifact="dylib",output=library_name("wrong"),
                                preserve_from=approval)
            diagnostic, = refused["diagnostics"]
            self.assertEqual(diagnostic["code"], "release_preservation_failed", refused)
            differences = {"lengths":[
                dict(argument=1, parameter=0, field=written, expected={"size":3}, actual={"size":4294967301}),
                dict(argument=4, parameter=2, field=consumed, expected={"size":4294967301}, actual={"size":3}),
            ]}
            sample, = diagnostic["release_preservation"]["items"]
            self.assertEqual(sample["c_output_differences"], differences)
            self.assertEqual(graph.read_bytes(), base.read_bytes())
            self.assertFalse((root / library_name("wrong")).exists())
            repair = diagnostic["release_preservation"]["checks"]["c_output_slot_edits"]
            self.assertEqual(repair, [dict(op="replace", id=boundary, node=declaration)])
            retried = self.call(graph, "deliver", revision=1, edits=[*edits, *repair], artifact="dylib",
                                output=library_name("restored"), preserve_from=approval, dry_run=True)
            self.assertEqual(retried["artifact"]["status"], "verified", retried)
            self.assertEqual(graph.read_bytes(), base.read_bytes())
            receipt = self.call(graph,"apply",revision=1,verify=True,edits=edits)
            self.assertEqual(receipt.get("verified_requirements"), [example], receipt)
            compare = dict(base=base.name,section="prior_summary",example_scope="affected",compare_baseline=True)
            review = self.call(graph,"review",**compare)
            self.assertEqual(review["baseline_comparison"]["regression"], 1, review)
            self.assertEqual(review["items"][0]["c_output_differences"], differences)
            self.assertNotIn("diagnostics", self.call(graph,"build",**build))
            self.assertEqual(run([executable], root, 3)[0], 1)
            review = self.call(graph,"review",base=base.name,section="preservation")
            self.assertEqual(review["preservation"]["c_abi"]["preserved"], 1)
            self.assertEqual(review["preservation"]["status"], "failed")
            self.assertEqual(review["items"][0]["c_output_differences"], differences)
            self.assertEqual(review["preservation"]["c_output_slot_edits"], repair)
            before = graph.read_bytes()
            unrelated = graph.with_name("another-failure.spg.json")
            unrelated.write_bytes(before)
            extra = self.call(unrelated, "apply", revision=2, edits=[
                dict(op="replace", id=written_value, node=dict(kind="size", value="4294967302")),
            ])
            self.assertEqual(extra["revision"], 3, extra)
            mixed = self.call(unrelated, "review", base=base.name, section="preservation")
            self.assertEqual(mixed["preservation"]["baseline_comparison"]["regression"], 1, mixed)
            self.assertNotIn("c_output_slot_edits", mixed["preservation"])
            invalid = dict(result_binding, lengths=[lengths[0], {"parameter":1,"field":written}])
            refused = self.call(graph,"apply",revision=2,edits=[
                dict(op="replace",id=boundary,node=dict(declaration,result=invalid)),
            ])
            self.assertEqual(refused["diagnostics"][0]["code"], "invalid_c_export_result")
            self.assertEqual(graph.read_bytes(), before)

            response = self.call(graph,"apply",revision=2,edits=[
                dict(op="replace",id=result,node=dict(kind="record_value",record=record,fields=[
                    fields[0], {"field":consumed,"value":written_value}, {"field":written,"value":consumed_value},
                ])),
            ])
            self.assertNotIn("diagnostics", response)
            review = self.call(graph,"review",**compare)
            self.assertEqual(review["baseline_comparison"]["passes_in_both"], 1, review)

            restored = self.call(graph,"apply",revision=3,verify=True,edits=[
                dict(op="replace",id=boundary,node=declaration),
                dict(op="replace",id=result,node=dict(kind="record_value",record=record,fields=fields)),
                dict(op="bind_c_argument",symbol="inspect", variant="inspect_default", argument=1, value=-9,
                     inherit_examples=True),
            ])
            inherited, = restored["refactorings"]
            self.assertEqual(inherited["inherited_examples"], 1)
            self.assertEqual(len(restored["verified_requirements"]), 2)
            nodes = json.loads(graph.read_bytes())["nodes"]
            bound = nodes[str(inherited["id"])]
            self.assertEqual(bound["result"]["lengths"], [lengths[0], {"parameter":1,"field":written}])

            incompatible = {key: value for key, value in declaration.items() if key != "result"}
            receipt = self.call(graph,"apply",revision=4,edits=[
                dict(op="set_requirement_retained",id=example,retained=False),
                dict(op="remove",id=example),
                dict(op="replace",id=boundary,node=dict(incompatible,function=scalar)),
            ])
            self.assertNotIn("diagnostics", receipt)
            review = self.call(graph,"review",base=base.name,section="prior_c_abi")
            self.assertEqual(review["prior_c_abi"]["changed_signatures"], 1)
            self.assertEqual([(row["argument"],row["length_passing"]) for row in review["items"][0]["parameters"]],
                             [(0,{"before":"pointer","after":"value"}),(2,{"before":"pointer","after":"value"})])
            review = self.call(graph,"review",**compare)
            self.assertEqual(review["baseline_comparison"]["candidate_unchecked"], 1)
            self.assertEqual(review["items"][0]["reason"], "incompatible_c_boundary")

    def test_tracked_same_type_argument_reorder_is_reported_separately_from_the_abi(self):
        for old_values in ((5, 5), (7, 2)):
            with self.subTest(old_values=old_values), tempfile.TemporaryDirectory() as temp:
                root = Path(temp).resolve()
                graph = root / "ordered.spg.json"
                e = GraphEdits()
                left = e.node("parameter", name="first", ty="byte_view")
                right = e.node("parameter", name="second", ty="byte_view")

                def byte(param):
                    return e.node("view_byte", view=e.read(param), index=e.node("size", value=0))

                function = e.function("ordered", [left, right], e.binary("subtract", byte(left), byte(right)))
                boundary = e.node("c_export", symbol="ordered", function=function, signature=dict(
                    params=["const_u8_bytes", "const_u8_bytes"], returns="i32"))
                e.node("module", name="ordering", functions=[function], exports=[function])
                first, second = old_values
                example = e.node("requirement", statement="Observe the old C argument order", targets=[boundary],
                                 retained=True, inputs=[[first], [second]], expected_result=first-second)
                e.commit(self.binary, graph)
                untracked = root / "untracked.spg.json"
                untracked.write_bytes(graph.read_bytes())
                self.assertEqual(run([self.binary, "track-ids", graph], root, 30)[0], 0)
                git(root, "init", "--quiet")
                git(root, "add", graph.name)
                git(root, "commit", "--quiet", "-m", "Approve original C argument order")
                base = git(root, "rev-parse", "HEAD").stdout.strip()
                review_args = dict(base_commit=base, section="prior_c_abi")
                old_library = library_name("libbilling")
                self.assertNotIn("diagnostics", self.call(graph, "build", artifact="dylib", output=old_library))
                self.assertNotIn("diagnostics", self.call(graph, "build", artifact="c_header", output="billing.h"))
                old_header = (root / "billing.h").read_bytes()
                caller = self.link(root, "old-caller", """
                    #include "billing.h"
                    int main(void) {
                        const uint8_t left[] = {7};
                        const uint8_t right[] = {2};
                        return ordered(left, 1, right, 1) == 5 ? 0 : 1;
                    }""")
                self.assertEqual(run([caller], root, 5)[0], 0)

                state = json.loads(graph.read_bytes())
                renamed = dict(state["nodes"][str(left)], name="first_value")
                changed = self.call(graph, "apply", revision=state["revision"], edits=[
                    dict(op="replace", id=left, node=renamed)
                ])
                self.assertNotIn("diagnostics", changed)
                self.assertFalse(self.call(graph, "review", **review_args)["items"])

                state = json.loads(graph.read_bytes())
                reorder = dict(state["nodes"][str(function)], params=[right, left])
                edits = [dict(op="replace", id=function, node=reorder)]
                if first != second:
                    cases = dict(state["nodes"][str(example)], inputs=[[second], [first]], retained=False)
                    edits.extend([
                        dict(op="set_requirement_retained", id=example, retained=False),
                        dict(op="replace", id=example, node=cases),
                        dict(op="set_requirement_retained", id=example, retained=True),
                    ])
                changed = self.call(graph, "apply", revision=state["revision"], verify=True, edits=edits)
                self.assertNotIn("diagnostics", changed)
                review = self.call(graph, "review", **review_args)
                summary = review["prior_c_abi"]
                self.assertEqual(summary["preserved"], 1)
                self.assertEqual(summary["changed_signatures"], 0)
                self.assertEqual(summary["changed_parameter_bindings"], 1)
                change, = review["items"]
                self.assertEqual(change["status"], "changed_parameter_bindings")
                self.assertEqual(change["changed_arguments"], 4)
                self.assertEqual(change["arguments"], [
                    dict(argument=0, part="address", base_parameter=left, current_parameter=right),
                    dict(argument=1, part="length", base_parameter=left, current_parameter=right),
                    dict(argument=2, part="address", base_parameter=right, current_parameter=left),
                    dict(argument=3, part="length", base_parameter=right, current_parameter=left),
                ])
                legacy = self.call(graph, "review", base=untracked.name, section="prior_c_abi")
                self.assertFalse(legacy["items"])
                self.assertNotIn("changed_parameter_bindings", legacy["prior_c_abi"])
                self.assertNotIn("diagnostics", self.call(graph, "build", artifact="c_header", output="after.h"))
                self.assertEqual((root / "after.h").read_bytes(), old_header)

                reviewed = self.call(graph, "review", base_commit=base, section="preservation")
                self.assertEqual(reviewed["preservation"]["c_abi"]["changed_signatures"], 0)
                self.assertEqual(reviewed["preservation"]["c_abi"]["changed_parameter_bindings"], 1)
                self.assertIn("changed_parameter_bindings", [row.get("status") for row in reviewed["items"]])
                release = self.call(graph, "deliver", revision=changed["revision"], edits=[],
                                    artifact="dylib", output=library_name("candidate"), preserve_from=base)
                if first != second:
                    self.assertEqual(reviewed["preservation"]["baseline_comparison"]["regression"], 1)
                    self.assertEqual(release["diagnostics"][0]["code"], "release_preservation_failed", release)
                    self.assertFalse((root / library_name("candidate")).exists())
                    continue
                self.assertEqual(reviewed["preservation"]["status"], "passed")
                self.assertNotIn("diagnostics", release)
                # Rebuild at the old link name. The previously compiled C client
                # still uses the former physical arguments and observes the change.
                (root / old_library).unlink()
                self.assertNotIn("diagnostics", self.call(graph, "build", artifact="dylib", output=old_library))
                self.assertEqual(run([caller], root, 5)[0], 1)

                declaration = state["nodes"][str(boundary)]
                declaration["layout"] = dict(arguments=[
                    dict(part=part, parameter=parameter)
                    for parameter in (1, 0) for part in ("address", "length")
                ])
                explicit = self.call(graph, "apply", revision=changed["revision"],
                                     edits=[dict(op="replace", id=boundary, node=declaration)])
                self.assertNotIn("diagnostics", explicit)
                layout, = self.call(graph, "review", **review_args)["items"]
                self.assertTrue(layout["changed_layout"])
                self.assertEqual(layout["status"], "changed_signature")
                (root / old_library).unlink()
                self.assertNotIn("diagnostics", self.call(graph, "build", artifact="dylib", output=old_library))
                self.assertEqual(run([caller], root, 5)[0], 0)

    def test_inherit_c_examples_copies_only_relevant_retained_observations(self):
        with tempfile.TemporaryDirectory() as temp:
            graph = Path(temp) / ARTIFACTS["mizume"]
            e = GraphEdits()
            original = e.function("fixed", [], e.integer(1))
            replacement = e.function("replacement", [], e.integer(7))
            n, = e.parameters(["number"])
            result = e.binary("add",e.read(n),e.node("call",function=original,args=[]))
            function = e.function("entry", [n], result)
            boundary = e.node("c_export", symbol="entry", function=function, arity=1)
            e.node("module",name="module",functions=[original,replacement,function],exports=[original,function])

            def case(target, number, expected, retained=True, **options):
                return e.node("requirement", statement="Observe an entry point", targets=[target],
                              inputs=[number], expected_result=expected, retained=retained, **options)

            case(function, 0, 1)
            case(function, 0, 1)
            case(function, 1, 2)
            case(boundary, 1, 2)
            case(function, 2, 3, retained=False)
            case(function, 3, 10, substitute={"function":original,"replacement":replacement})
            e.commit(self.binary, graph)
            edit = dict(op="inherit_c_examples",id=boundary)
            refusal = self.call(graph,"apply",revision=1,edits=[dict(edit,id=function)])
            self.assertEqual(refusal["diagnostics"][0]["code"], "expected_c_export")
            result = self.call(graph,"apply",revision=1,edits=[edit],verify=True)
            self.assertEqual(result.get("refactorings"), [
                {"edit":0,"c_export":boundary,"inherited_examples":1},
            ],result)
            self.assertEqual(len(result["verified_requirements"]), 7)
            inherited, = [node for node in json.loads(graph.read_bytes())["nodes"].values()
                          if node.get("statement","").startswith("Check C entry point")]
            self.assertEqual((inherited["targets"],inherited["inputs"],inherited["expected_result"]),
                             ([boundary],[0],1))
            replay = self.call(graph,"apply",revision=2,edits=[edit])
            self.assertEqual(replay["refactorings"][0]["inherited_examples"],0)

            state = json.loads(graph.read_bytes())
            alias = state["next_id"]
            result = self.call(graph, "apply", revision=state["revision"], verify=True, edits=[
                dict(op="insert", node=dict(kind="c_export", symbol="alias", function=function,
                                            signature=dict(params=["i32"], returns="i32"))),
                dict(op="insert", node=dict(kind="requirement", statement="New observation",
                                            targets=[boundary], inputs=[2], expected_result=3, retained=True)),
                dict(edit, id=alias, from_export=boundary),
            ])
            self.assertEqual(result.get("refactorings"), [
                dict(edit=2, c_export=alias, source_export=boundary, inherited_examples=2),
            ], result)
            inherited_inputs = {tuple(node["inputs"])
                                for node in json.loads(graph.read_bytes())["nodes"].values()
                                if node.get("targets") == [alias]}
            self.assertEqual(inherited_inputs, {(0,), (1,)})

    def test_external_library_uses_the_approved_c_contract_without_compiling_the_graph(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            graph = root / "approved.spg.json"
            e = GraphEdits()
            value, = e.parameters(("value",))
            function = e.function("project_function", [value], e.node("hole", ty="i32"))
            e.node("module", name="exports", functions=[function], exports=[function])
            export = e.node("c_export", symbol="fee", function=function, arity=1)
            requirement = e.node("requirement", statement="fee adds three", targets=[export],
                                 inputs=[5], expected_result=8, retained=True)
            e.node("requirement", statement="A pure implementation check is outside this audit", targets=[function],
                   inputs=[0], expected_result=3, retained=True)
            e.node("requirement", statement="An unapproved case is outside this audit", targets=[export],
                   inputs=[1], expected_result=-1, retained=False)
            e.commit(self.binary, graph)
            saved = graph.read_bytes()

            def check_library(symbol, default):
                source = root / "external.c"
                source.write_text(f"#include <stdint.h>\nint32_t {symbol}(int32_t n) {{ return n + {default}; }}\n")
                artifact = root / library_name("external")
                code, _, error, _ = run(["clang", *SHARED_COMPILER_OPTIONS, source, "-o", artifact], root, 30)
                self.assertEqual(code, 0, error)
                initial = artifact.read_bytes()
                status, output, report, _ = run([self.binary, "check-library", graph, artifact], root, 30)
                self.assertEqual(graph.read_bytes(), saved)
                self.assertEqual(artifact.read_bytes(), initial)
                return status, json.loads(output), hashlib.sha256(initial).hexdigest()

            success, checked, digest = check_library("fee", 3)
            self.assertEqual(success, 0, checked)
            self.assertEqual(checked["checked_examples"], 1)
            evidence = checked["baseline_evidence"]
            self.assertEqual(evidence["passed"], [])
            self.assertEqual(evidence["library"], {"sha256": digest, "passed": [requirement]})
            header = root / "public.h"
            header.write_text("int fee(int input);\n")
            artifact = root / library_name("external")
            status, output, _, _ = run([self.binary, "check-library", graph, artifact, header], root, 30)
            self.assertEqual(status, 0, output)
            self.assertEqual(json.loads(output), checked)
            header.write_text("unsigned int fee(int input);\n")
            status, output, _, _ = run([self.binary, "check-library", graph, root / library_name("missing"), header], root, 30)
            self.assertEqual(status, 1, output)
            self.assertEqual(json.loads(output)["diagnostics"][0]["code"], "c_header_binding_mismatch")

            wrong, rejected, _ = check_library("fee", 2)
            self.assertEqual(wrong, 1, rejected)
            self.assertNotIn("baseline_evidence", rejected)
            failure, = [item for item in rejected["diagnostics"] if item["code"] == "function_example_failed"]
            self.assertEqual((failure["node"], failure["function_result"]["actual"]), (requirement, 7))
            missing, rejected, _ = check_library("another_symbol", 3)
            self.assertEqual(missing, 1, rejected)
            self.assertNotIn("baseline_evidence", rejected)

    def test_declare_c_contracts_builds_typed_holes_and_checks_physical_slots(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            graph = root / "contract.spg.json"
            header = root / "public.h"
            header.write_text("#include <stddef.h>\n#include <stdint.h>\n"
                              "int copy_bytes(uint8_t *, size_t *, const uint8_t *, size_t *);\n"
                              "size_t live_count(void);\n")
            arguments = [
                dict(kind="bytes", address=0, length=1),
                dict(kind="bytes", address=2, length=3),
            ]
            counted = dict(symbol="copy_bytes", arguments=arguments,
                           returned_lengths=[dict(parameter=0, name="written"),
                                             dict(parameter=1, name="consumed")])
            scalar = dict(symbol="live_count", arguments=[])
            edit = dict(op="declare_c_contracts", header=header.name, module="public_contract",
                        contracts=[scalar, counted])
            repeated_argument = dict(edit, contracts=[scalar, dict(counted, arguments=[arguments[0]] * 2)])
            failed = self.call(graph, "apply", revision=0, edits=[repeated_argument])
            self.assertEqual(failed["diagnostics"][0]["code"], "invalid_c_binding")
            self.assertFalse(graph.exists())
            response = self.call(graph, "apply", revision=0, edits=[edit])
            receipt, = response["refactorings"]
            uncounted, boundary = receipt["declared_contracts"]
            self.assertEqual((uncounted["symbol"], boundary["symbol"]), ("live_count", "copy_bytes"))
            state = json.loads(graph.read_bytes())["nodes"]
            self.assertEqual(state[str(uncounted["result_hole"])], {"kind": "hole", "ty": "size"})
            result = boundary["result"]
            self.assertEqual(state[str(boundary["result_hole"])],
                             {"kind": "hole", "ty": {"record": result["record"]}})
            self.assertEqual([state[str(id)]["ty"] for id in boundary["parameters"]],
                             ["byte_output", "byte_view"])
            self.assertEqual([(field["parameter"], state[str(field["field"])]["name"])
                              for field in result["lengths"]], [(0, "written"), (1, "consumed")])
            self.assertEqual(state[str(receipt["module"])]["exports"], [uncounted["function"], boundary["function"]])
            self.assertEqual(state[str(boundary["export"])]["result"], result)

    def test_public_c_slots_and_signed_error_policy_use_one_layout(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            graph = root / "layout.spg.json"
            header = root / "public.h"
            header.write_text("#include <stdint.h>\n"
                              "int routed(int room, uint8_t *out, int adjust, int used, const uint8_t *in);\n")
            arguments = [
                dict(kind="bytes", address=4, length=3),
                dict(kind="value", parameter=2),
                dict(kind="bytes", address=1, length=0),
            ]
            spec = dict(symbol="routed", arguments=arguments)
            edit = dict(op="declare_c_contracts", header=header.name, module="public",
                        contracts=[spec])
            for invalid in (spec, dict(spec, on_negative_length={"size":0})):
                result = self.call(graph, "apply", revision=0,
                                   edits=[dict(edit, contracts=[invalid])])
                self.assertEqual(result["diagnostics"][0]["code"], "invalid_c_argument_layout")
                self.assertFalse(graph.exists())

            receipt = self.call(graph, "apply", revision=0,
                                edits=[dict(edit, contracts=[dict(spec, on_negative_length=-77)])])
            declared, = receipt["refactorings"][0]["declared_contracts"]
            function, boundary = declared["function"], declared["export"]
            fixture = dict(output=dict(initial=[99, 99], expected=[7, 99]))
            expected = [7, 9, 23]
            edits = self.working_edits(graph)
            requirement = edits.node("requirement", statement="Observe independent input and output lengths",
                                     targets=[boundary], retained=True, inputs=[expected, 100, fixture],
                                     expected_result=123)
            edits.commit(self.binary, graph)
            library = library_name("libbilling")
            archive_source = root / "legacy.c"
            archive_source.write_text("""
                #include "public.h"
                int routed(int room, uint8_t *out, int adjust, int used, const uint8_t *in) {
                    if (room < 0 || used < 0) return -77;
                    if (room && used) out[0] = in[0];
                    return adjust + (used > 2 ? in[2] : 0);
                }
            """)
            legacy = root / library_name("liblegacy")
            code, _, error, _ = run(["clang", "-shared", archive_source, "-o", legacy], root, 30)
            self.assertEqual(code, 0, error)
            code, output, error, _ = run([self.binary, "check-library", graph, legacy, header], root, 30)
            self.assertEqual(code, 0, error or output)
            result = json.loads(output)
            self.assertEqual(result["baseline_evidence"]["library"]["passed"], [requirement])

            before = json.loads(graph.read_bytes())
            body = before["nodes"][str(function)]["body"]
            source, scalar, destination = declared["parameters"]
            edits = self.working_edits(graph)
            byte = edits.node("view_byte", view=edits.read(source), index=edits.node("size", value=0))
            store = edits.node("view_write_byte", view=edits.read(destination),
                               index=edits.node("size", value=0), value=byte)
            statement = edits.node("let", name="written", ty="bool", value=store)
            last = edits.node("view_byte", view=edits.read(source), index=edits.node("size", value=2))
            edits.requests.extend([
                dict(op="replace", id=body, node=dict(kind="block", statements=[statement])),
                dict(op="replace", id=declared["result_hole"],
                     node=dict(kind="binary", op="add", left=edits.read(scalar), right=last)),
            ])
            edits.commit(self.binary, graph)
            self.assertTrue(self.call(graph, "verify")["function_checks"][0]["passed"])
            state, _ = inspect_solution(self.binary, graph)
            bound = self.call(graph, "apply", revision=state["revision"], edits=[
                dict(op="bind_c_argument", symbol="routed", argument=1, value=100,
                     variant="routed_fixed", inherit_examples=True)
            ])
            self.assertNotIn("diagnostics", bound)
            self.assertTrue(all(row["passed"] for row in self.call(graph, "verify")["function_checks"]))

            self.assertNotIn("diagnostics", self.call(graph, "build", artifact="dylib", output=library))
            self.assertNotIn("diagnostics", self.call(graph, "build", artifact="c_header", output="generated.h"))
            client = self.link(root, "client", """
                #include <limits.h>
                #include "public.h"
                #include "generated.h"
                int main(void) {
                    uint8_t out[] = {99, 99, 99};
                    const uint8_t bytes[] = {7, 9, 23, 88};
                    if (routed(2, out, 100, 3, bytes) != 123 || out[0] != 7 || out[1] != 99) return 1;
                    uint8_t wide_out[65536] = {0};
                    if (routed(sizeof wide_out, wide_out, 100, 3, bytes) != 123 || wide_out[0] != 7) return 2;
                    if (routed(0, out, 100, 0, bytes) != 99 || out[0] != 7) return 3;
                    if (routed(INT32_MIN, 0, 100, 3, 0) != -77) return 4;
                    if (routed(2, 0, 100, -1, 0) != -77) return 5;
                    if (routed_fixed(2, out, 3, bytes) != 123) return 6;
                    return 0;
                }""")
            self.assertEqual(run([client], root, 3)[0], 0)

            original = root / "approved.spg.json"
            before = graph.read_bytes()
            original.write_bytes(before)
            git(root, "init", "--quiet")
            git(root, "add", graph.name)
            git(root, "commit", "--quiet", "-m", "Approve the C argument and length associations")
            approval = git(root, "rev-parse", "HEAD").stdout.strip()
            state = json.loads(before)
            declaration = state["nodes"][str(boundary)]
            layout = declaration["layout"]
            self.assertEqual(layout["on_negative_length"], -77)
            layout["arguments"][0], layout["arguments"][3] = layout["arguments"][3], layout["arguments"][0]
            edits = [dict(op="replace", id=boundary, node=declaration)]
            refused = self.call(graph, "deliver", revision=state["revision"], edits=edits,
                                output=library_name("unapproved"), artifact="dylib", preserve_from=approval)
            self.assertEqual(refused["diagnostics"][0]["code"], "release_preservation_failed", refused)
            self.assertFalse((root / library_name("unapproved")).exists())
            self.assertEqual(graph.read_bytes(), before)
            self.assertNotIn("diagnostics", self.call(graph, "apply", revision=state["revision"], edits=edits))
            review = self.call(graph, "review", base=original.name, section="prior_c_abi")
            self.assertEqual(review["prior_c_abi"]["changed_signatures"], 1)
            change, = review["items"]
            self.assertTrue(change["changed_layout"])
            self.assertEqual(change["changed_parameter_types"], 0)


    def test_external_observations_become_retained_examples_only_after_approval(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            header = root / "observe.h"
            header.write_text("#include <stddef.h>\n#include <stdint.h>\n"
                              "int observed(const uint8_t *src, uint8_t *dst, size_t *seen, size_t *written);\n")
            graph = root / "observe.spg.json"
            contracts = [dict(symbol="observed", arguments=[
                dict(kind="bytes", address=0, length=2),
                dict(kind="bytes", address=1, length=3),
            ], returned_lengths=[dict(parameter=0, name="seen"), dict(parameter=1, name="written")])]
            response = self.call(graph, "apply", revision=0, edits=[
                dict(op="declare_c_contracts", header=header.name, contracts=contracts, module="compat")
            ])
            declaration, = response["refactorings"][0]["declared_contracts"]
            export, result = declaration["export"], declaration["result"]
            before = graph.read_bytes()
            source = root / "library.c"
            source.write_text(r"""
                #include "observe.h"
                #include <stdio.h>
                #include <unistd.h>
                int observed(const uint8_t *src, uint8_t *dst, size_t *seen, size_t *written) {
                    fputs("legacy decoder writes progress\n", stdout);
                    fputs("legacy decoder completes the operation\n", stderr);
                    size_t consumed = *seen > 1 ? 2 : *seen;
                    size_t produced = consumed != 0 && *written != 0;
                    if (produced) dst[0] = src[0];
                    *seen = consumed;
                    *written = produced;
                #ifdef UNSTABLE
                    return (int)getpid();
                #elif defined(UPDATED)
                    if (produced) dst[0] ^= 0x0f;
                    return produced ? 19 : -3;
                #else
                    return produced ? 17 : -3;
                #endif
                }
            """)
            versions = {}
            for name, options in (("old", []), ("unstable", ["-DUNSTABLE"]),
                                  ("updated", ["-DUPDATED"])):
                image = root / library_name(name)
                code, _, error, _ = run(["clang", "-O2", *SHARED_COMPILER_OPTIONS,
                                         *options, source, "-o", image], root, 30)
                self.assertEqual(code, 0, error)
                versions[name] = image
            probes = root / "cases.json"
            probes.write_text(json.dumps(dict(export=export, cases=[
                dict(statement="Keep the external return and untouched bytes",
                     inputs=[[255, 128, 51], dict(output=dict(initial=[8, 199, 0]))]),
                dict(statement="Record the zero length boundary",
                     inputs=[[], dict(output=dict(initial=[]))]),
            ])))

            def observe(image, status):
                code, output, error, _ = run(
                    [self.binary, "observe-library", graph, image, header, probes], root, 30)
                self.assertEqual(code, status, output or error)
                self.assertEqual(graph.read_bytes(), before)
                return json.loads(output)

            unstable = observe(versions["unstable"], 1)
            self.assertEqual(unstable["diagnostics"][0]["code"], "unstable_library_observation")
            proposal = observe(versions["old"], 0)
            self.assertEqual(proposal["revision"], response["revision"])
            self.assertEqual(proposal["export"], export)
            self.assertEqual(proposal["library_sha256"], hashlib.sha256(versions["old"].read_bytes()).hexdigest())
            expected_fields = [result["returned"], *(entry["field"] for entry in result["lengths"])]
            cases = proposal["cases"]
            self.assertEqual(cases[0]["inputs"][1]["output"]["expected"], [255, 199, 0])
            self.assertEqual(cases[1]["inputs"][1]["output"]["expected"], [])
            for case, values in zip(cases, [(17, 2, 1), (-3, 0, 0)]):
                expected = dict(zip(map(str, expected_fields), [values[0], *({"size": v} for v in values[1:])]))
                self.assertEqual(case["expected_result"], dict(record=result["record"], fields=expected))

            candidate = root / "observed.json"
            edit = dict(op="retain_c_observations", observations=candidate.name)
            for damaged in (dict(proposal, graph_sha256="0" * 64),
                            dict(proposal, cases=[dict(cases[0], inputs=[cases[0]["inputs"][0]])])):
                candidate.write_text(json.dumps(damaged))
                refused = self.call(graph, "apply", revision=response["revision"], edits=[edit])
                self.assertEqual(refused["diagnostics"][0]["code"], "invalid_library_observations")
                self.assertEqual(graph.read_bytes(), before)
            candidate.write_text(json.dumps(proposal))
            applied = self.call(graph, "apply", revision=response["revision"], edits=[edit])
            self.assertNotIn("diagnostics", applied, applied)
            imported = applied["refactorings"][0]["retained_c_observations"]
            self.assertEqual(imported["library_sha256"], proposal["library_sha256"])
            self.assertEqual(len(imported["requirements"]), 2)

            code, output, error, _ = run(
                [self.binary, "check-library", graph, versions["old"], header], root, 30)
            self.assertEqual(code, 0, error or output)
            self.assertEqual(json.loads(output)["baseline_evidence"]["library"]["passed"],
                             imported["requirements"])
            self.assertEqual(self.call(graph, "apply", revision=applied["revision"],
                                       edits=[edit])["diagnostics"][0]["code"],
                             "invalid_library_observations")

            before = graph.read_bytes()
            explicit = observe(versions["updated"], 0)
            probes.write_text(json.dumps(dict(export=export, cases=[
                dict(from_requirement=requirement, statement=case["statement"])
                for requirement, case in zip(imported["requirements"], cases, strict=True)
            ])))
            observed = observe(versions["updated"], 0)
            self.assertEqual(observed, explicit)
            revised, _ = observed["cases"]
            self.assertEqual(revised["inputs"][1]["output"]["expected"], [240, 199, 0])
            self.assertEqual(revised["expected_result"]["fields"][str(expected_fields[0])], 19)


    def test_external_bundle_keeps_private_runtime_paths_and_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            package = root / "package"
            (package / "lib").mkdir(parents=True)
            (package / "runtime").mkdir()
            header = root / "fees.h"
            header.write_text("int fee(int value);\n")
            source = root / "fee.c"
            source.write_text('#include "fees.h"\nint adjust(int);\nint fee(int value) { return adjust(value * 3); }\n')
            dep_source = root / "adjust.c"
            dep = package / "runtime" / library_name("libmizume_bundle_rate")
            image = package / "lib" / library_name("libfee")
            manifest = package / "bundle.json"

            def build_adjustment(offset):
                dep_source.write_text(f"int adjust(int rate) {{ return rate + {offset}; }}\n")
                install = (["-Wl,-soname," + dep.name] if LINUX else
                           ["-install_name", "@loader_path/../runtime/" + dep.name])
                status, _, error, _ = run(
                    ["clang", *SHARED_COMPILER_OPTIONS, dep_source, *install, "-o", dep],
                    root, 30)
                self.assertEqual(status, 0, error)

            def pin_bundle():
                files = {file.relative_to(package).as_posix():hashlib.sha256(file.read_bytes()).hexdigest()
                         for file in (image, dep)}
                layout = {"format":1, "library":image.relative_to(package).as_posix(), "files":files}
                manifest.write_text(json.dumps(layout, indent=2))
                return layout

            def invoke(procedure, args, status):
                code, output, error, _ = run(
                    [self.binary, procedure, graph, *args], root, 30)
                self.assertEqual(code, status, output or error)
                return json.loads(output)

            build_adjustment(17)
            search = ["-Wl,-rpath,$ORIGIN/../runtime"] if LINUX else []
            code, _, error, _ = run(["clang", *SHARED_COMPILER_OPTIONS, source, dep, *search, "-o", image],
                                     root, 30)
            self.assertEqual(code, 0, error)
            self.assertEqual(ctypes.CDLL(str(image)).fee(9), 44)
            recorded_layout = pin_bundle()
            image_digest = recorded_layout["files"][recorded_layout["library"]]

            graph = root / "fees.spg.json"
            code = self.call(graph, "apply", revision=0, edits=[
                dict(op="declare_c_contracts", header=header.name, module="fees",
                     contracts=[dict(symbol="fee", arguments=[{"kind":"value", "parameter":0}])])
            ])
            declared, = code["refactorings"][0]["declared_contracts"]
            probes = root / "fees-inputs.json"
            probes.write_text(json.dumps(dict(export=declared["export"], cases=[
                dict(statement="Keep the independently verified fee", inputs=[value])
                for value in (-9, 0, 9)
            ])))
            failed = invoke("observe-library", [image, header, probes], 1)
            self.assertEqual(failed["diagnostics"][0]["code"], "incomplete_library_observation")
            captured = invoke("observe-library", ["--bundle", manifest, header, probes], 0)
            self.assertEqual(captured["library_sha256"], image_digest)
            self.assertEqual([case["expected_result"] for case in captured["cases"]], [-10, 17, 44])
            proposal = root / "observed.json"
            proposal.write_text(json.dumps(captured))
            registered = self.call(graph, "apply", revision=code["revision"], edits=[
                dict(op="retain_c_observations", observations=proposal.name)
            ])
            recorded = invoke("check-library", ["--bundle", manifest, header], 0)
            evidence = recorded["baseline_evidence"]
            library = evidence["library"]
            self.assertEqual(evidence["format"], 4)
            self.assertEqual(library["sha256"], image_digest)
            self.assertEqual(library["runtime_bundle_sha256"], captured["runtime_bundle_sha256"])
            self.assertEqual(library["passed"], registered["refactorings"][0]["retained_c_observations"]["requirements"])

            build_adjustment(19)
            old_pin = invoke("check-library", ["--bundle", manifest, header], 1)
            self.assertEqual(old_pin["diagnostics"][0]["code"], "runtime_bundle_digest_mismatch")
            changed_layout = pin_bundle()
            self.assertEqual(changed_layout["files"][changed_layout["library"]], image_digest)
            new_pin = invoke("check-library", ["--bundle", manifest, header], 1)
            self.assertNotIn("baseline_evidence", new_pin)
            self.assertEqual(new_pin["diagnostics"][0]["code"], "function_example_failed")
            self.assertIn(new_pin["diagnostics"][0]["function_result"]["actual"], (-8, 19, 46))
            outside = dict(changed_layout, files={**changed_layout["files"], "../fees.h": "0" * 64})
            manifest.write_text(json.dumps(outside))
            invalid = invoke("check-library", ["--bundle", manifest, header], 1)
            self.assertEqual(invalid["diagnostics"][0]["code"], "invalid_runtime_bundle")

            # The later release has only the approved graph and observation evidence.
            (root / "evidence.json").write_text(json.dumps(evidence))
            git(root, "init", "--quiet")
            git(root, "add", graph.name, "evidence.json")
            git(root, "commit", "--quiet", "-m", "Approve observations from the whole legacy runtime")
            approval = git(root, "rev-parse", "HEAD").stdout.strip()
            package.rename(root / "legacy-unavailable")
            edit = self.working_edits(graph)
            read = edit.read(declared["parameters"][0])
            scaled = edit.binary("multiply", read, edit.integer(3))
            adjustment = edit.integer(17)
            edit.requests.append(dict(op="replace", id=declared["result_hole"],
                                      node=dict(kind="binary", op="add", left=scaled, right=adjustment)))
            result = self.call(graph, "deliver", revision=registered["revision"], edits=edit.requests[1:],
                               output=library_name("verified"), artifact="dylib",
                               preserve_from=approval, baseline_evidence="evidence.json")
            self.assertNotIn("diagnostics", result, result)
            reused = result["preservation"]["baseline_evidence"]
            self.assertEqual(reused["runtime_bundle_sha256"], captured["runtime_bundle_sha256"])
            self.assertEqual(reused["used"], 3)
            self.assertEqual(ctypes.CDLL(str(root / library_name("verified"))).fee(9), 44)


class WordOperationsTests(unittest.TestCase):
    def test_full_width_results_with_variable_and_negative_counts(self):
        with tempfile.TemporaryDirectory() as temp:
            project = Path(temp)
            binary = regression_binary()
            graph = project / ARTIFACTS["mizume"]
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
