"""Exercise the Git-scoped proof API, including native confirmation of witnesses."""

import os
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from benchmarks.compatibility.crc32c.crc32c_table_proof import low_byte
from benchmarks.support import GraphEdits, call, regression_binary
from benchmarks.recovery.history_recovery_trials import git


class ScalarEquivalenceTests(unittest.TestCase):
    binary = regression_binary()

    def commit(self, graph, e):
        e.commit(self.binary, graph)
        root = graph.parent
        git(root, "init", "--quiet")
        git(root, "add", graph.name)
        git(root, "commit", "--quiet", "-m", "Approve the scalar baseline")
        return git(root, "rev-parse", "HEAD").decode().strip()

    def test_record_with_binary64_is_outside_the_integer_solver_fragment(self):
        with TemporaryDirectory() as directory:
            graph = Path(directory).resolve() / "real.spg.json"
            edits = GraphEdits()
            field = edits.node("record_field", name="reading", ty="f64")
            record = edits.node("record_type", name="reading", fields=[field])
            value = edits.node("f64", value={"decimal": "0"})
            result = edits.node("record_value", record=record, fields=[{"field": field, "value": value}])
            function = edits.node("function", name="latest", params=[], returns={"record": record},
                                  body=edits.node("block", statements=[]), result=result)
            edits.node("module", name="sensor", functions=[function], exports=[function])
            edits.node("requirement", targets=[function], statement="Return positive zero",
                       retained=True, inputs=[], expected_result={
                           "record": record, "fields": {field: {"f64": {"decimal": "0"}}},
                       })
            approved = self.commit(graph, edits)
            reply, verified = call(self.binary, graph, "verify", dict(strict=True, summary=True))
            self.assertFalse(reply["isError"], verified)
            self.assertEqual(verified["native_checks"], 1)
            reply, applied = call(self.binary, graph, "apply", dict(revision=1, edits=[
                {"op": "replace", "id": value,
                 "node": {"kind": "f64", "value": {"bits": "9223372036854775808"}}},
            ]))
            self.assertFalse(reply["isError"], applied)
            reply, review = call(self.binary, graph, "review", dict(
                section="equivalence", base_commit=approved, revision=2, target=function,
            ))
            self.assertFalse(reply["isError"], review)
            self.assertEqual(review["equivalence"]["status"], "unsupported")
            self.assertEqual(review["equivalence"]["reason"], "unsupported_value_type")
            _, checked = call(self.binary, graph, "verify", dict(strict=True, summary=True))
            self.assertIn("function_example_failed",
                          {diagnostic["code"] for diagnostic in checked["diagnostics"]})

    def test_pinned_commit_and_analysis_bounds_work_without_a_solver(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / "program.spg.json"
            e = GraphEdits()
            value = e.integer(5)
            entry_body = e.node("block",statements=[])
            function = e.node("function",name="public",params=[],returns="i32",body=entry_body,result=value)
            e.node("module", name="external", functions=[function], exports=[function])
            base = self.commit(graph, e)
            arguments = dict(section="equivalence", target=function, revision=1)
            with patch.dict(os.environ, {"MIZUME_Z3":str(root / "uninstalled-z3")}):
                reply, result = call(self.binary, graph, "review", dict(arguments, base_commit=base))
                self.assertFalse(reply["isError"], result)
                self.assertEqual(result["equivalence"], dict(status="equivalent"))

            changed = dict(op="replace", id=value, node=dict(kind="i32", value=6))
            reply, applied = call(self.binary, graph, "apply", dict(revision=1, edits=[changed]))
            self.assertFalse(reply["isError"], applied)
            arguments["revision"] = 2
            with patch.dict(os.environ, {"MIZUME_Z3": "relative"}):
                reply, result = call(self.binary, graph, "review", dict(arguments, base_commit=base))
                self.assertFalse(reply["isError"], result)
                self.assertEqual(result["equivalence"], dict(status="inconclusive", reason="solver_path_not_absolute"))

            with patch.dict(os.environ, {"MIZUME_Z3":str(root / "uninstalled-z3")}):
                reply, refused = call(self.binary,graph,"review",dict(arguments,base_commit="HEAD"))
                self.assertTrue(reply["isError"],refused)
                self.assertEqual(refused["diagnostics"][0]["code"],"invalid_arguments")
                reply, result = call(self.binary,graph,"review",dict(arguments,base_commit=base))
                self.assertFalse(reply["isError"],result)
                self.assertEqual(result["equivalence"],dict(status="inconclusive",reason="solver_unavailable"))
                reply, refused = call(self.binary,graph,"review",dict(arguments,base_commit=base,target=value))
                self.assertTrue(reply["isError"],refused)
                self.assertEqual(refused["diagnostics"][0]["code"],"invalid_equivalence_target")

            loop, body, condition = e.next_id+2, e.next_id+1, e.next_id
            edits = [
                dict(op="insert",node=dict(kind="bool",value=False)),
                dict(op="insert",node=dict(kind="block",statements=[])),
                dict(op="insert",node=dict(kind="while",condition=condition,body=body)),
                dict(op="replace",id=entry_body,node=dict(kind="block",statements=[loop])),
            ]
            reply, applied = call(self.binary,graph,"apply",dict(revision=2,edits=edits))
            self.assertFalse(reply["isError"],applied)
            reply, result = call(self.binary,graph,"review",dict(arguments,base_commit=base,revision=3))
            self.assertFalse(reply["isError"],result)
            self.assertEqual(result["equivalence"],dict(status="unsupported",side="candidate",node=loop,
                                                        reason="unsupported_statement"))

    def test_only_commutative_operand_swaps_have_identical_terms(self):
        with TemporaryDirectory() as directory:
            graph = Path(directory).resolve() / "program.spg.json"
            e = GraphEdits()
            functions = {}
            edits = []
            for operator in ("add", "subtract"):
                a, b = e.parameters(("a", "b"))
                left, right = e.read(a), e.read(b)
                result = e.binary(operator, left, right)
                functions[operator] = e.function(operator, [a, b], result)
                edits.append(dict(op="replace", id=result,
                                  node=dict(kind="binary", op=operator, left=right, right=left)))
            roots = list(functions.values())
            e.node("module", name="api", functions=roots, exports=roots)
            approved = self.commit(graph, e)
            reply, applied = call(self.binary, graph, "apply", dict(revision=1, edits=edits))
            self.assertFalse(reply["isError"], applied)
            request = dict(section="equivalence", base_commit=approved, revision=2)
            with patch.dict(os.environ, {"MIZUME_Z3":str(graph.with_name("missing-z3"))}):
                for operator, status in (("add", "equivalent"), ("subtract", "inconclusive")):
                    reply, report = call(self.binary, graph, "review", dict(request, target=functions[operator]))
                    self.assertFalse(reply["isError"], report)
                    self.assertEqual(report["equivalence"]["status"], status)
            if os.environ.get("MIZUME_Z3") or which("z3"):
                reply, report = call(self.binary, graph, "review", dict(request, target=functions["subtract"]))
                self.assertFalse(reply["isError"], report)
                self.assertEqual(report["equivalence"]["status"], "different")
                self.assertNotEqual(report["equivalence"]["baseline_result"], report["equivalence"]["candidate_result"])

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
    def test_choice_proofs_use_only_declared_values_and_replay_a_named_witness(self):
        with TemporaryDirectory() as directory:
            graph = Path(directory).resolve() / "choice.spg.json"
            e = GraphEdits()
            ok = e.node("choice_variant", name="ok", code=0)
            failed = e.node("choice_variant", name="failed", code=42)
            kind = e.node("choice_type", name="message", variants=[ok, failed])
            arg = e.node("parameter", name="diagnostic", ty=dict(choice=kind))
            result = e.node("choice_code", value=e.read(arg))
            exposed = e.function("code", [arg], result)
            raw, = e.parameters(["raw"])
            convert = e.node("choice_from_code", value=e.read(raw), choice=kind, fallback=ok)
            select = e.node("function", name="select", params=[raw], returns=dict(choice=kind),
                            body=e.node("block", statements=[]), result=convert)
            e.node("module", name="public", functions=[exposed, select], exports=[exposed, select])
            e.node("requirement", statement="Only declared values cross the boundary", retained=True,
                   targets=[select], inputs=[42], expected_result=dict(choice=kind, variant=failed))
            base = self.commit(graph, e)
            reply, evidence = call(self.binary, graph, "verify", dict(strict=True))
            self.assertFalse(reply["isError"], evidence)

            f = GraphEdits(1, e.next_id)
            zero = f.integer(0)
            body = f.node("let", name="mapped", ty="i32", value=zero)
            lowered = f.integer(42)
            alternate = f.node("set", binding=body, value=lowered)
            condition = f.node("choice_is", choice=kind, variant=ok, value=f.read(arg))
            branch = f.node("if", condition=condition,
                            then_block=f.node("block", statements=[]),
                            else_block=f.node("block", statements=[alternate]))
            nodes = {index: op["node"] for index, op in enumerate(e.requests[1:], 1) if op["op"]=="insert"}
            result_read = nodes[result]["value"]
            f.requests.extend((
                dict(op="replace", id=nodes[exposed]["body"], node=dict(kind="block",statements=[body,branch])),
                dict(op="replace", id=result, node=dict(kind="read",binding=body)),
                dict(op="remove",id=result_read),
            ))
            reply, edited = call(self.binary, graph, "apply", dict(revision=1, edits=f.requests[1:]))
            self.assertFalse(reply["isError"], edited)
            review = dict(section="equivalence", target=exposed, base_commit=base)
            reply, evidence = call(self.binary, graph, "review", review)
            self.assertFalse(reply["isError"], evidence)
            self.assertEqual(evidence["equivalence"]["status"], "equivalent", evidence)

            reply, edited = call(self.binary, graph, "apply", dict(revision=2, edits=[
                dict(op="replace", id=lowered, node=dict(kind="i32",value=43))]))
            self.assertFalse(reply["isError"], edited)
            reply, evidence = call(self.binary, graph, "review", review)
            self.assertFalse(reply["isError"], evidence)
            witness = evidence["equivalence"]
            self.assertEqual(witness["status"], "different", witness)
            self.assertEqual(witness["inputs"], [dict(choice=kind, variant=failed)])

    def test_choice_table_conversion_keeps_fallback_for_unknown_cells_or_defaults(self):
        with TemporaryDirectory() as directory:
            graph = Path(directory).resolve() / "choice-table.spg.json"
            e = GraphEdits()
            stopped = e.node("choice_variant", name="stopped", code=-1)
            ready = e.node("choice_variant", name="ready", code=42)
            choice = e.node("choice_type", name="state", variants=[stopped, ready])
            functions = []
            for label, cell, default in (("all_declared", 42, 42),
                                         ("unknown_cell", 41, 42),
                                         ("unknown_default", 42, 41)):
                index, = e.parameters(["index"])
                lookup = e.node("i32_table", index=e.read(index), values=[cell], default=default)
                value = e.node("choice_from_code", value=lookup, choice=choice, fallback=stopped)
                function = e.node("function", name=label, params=[index], returns=dict(choice=choice),
                                  body=e.node("block", statements=[]), result=value)
                functions.append(function)
                for input_index, code in ((0, cell), (-1, default)):
                    expected = dict(choice=choice, variant=ready if code == 42 else stopped)
                    e.node("requirement", statement="Decode the signed table result", targets=[function],
                           retained=True, inputs=[input_index], expected_result=expected)
            e.node("module", name="api", functions=functions, exports=functions)
            self.commit(graph, e)
            reply, evidence = call(self.binary, graph, "verify", dict(strict=True, summary=True))
            self.assertFalse(reply["isError"], evidence)
            self.assertEqual(evidence["native_checks"], 6)

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
    def test_native_witnesses_can_check_opaque_state_without_a_public_literal(self):
        with TemporaryDirectory() as directory:
            graph = Path(directory).resolve() / "private.spg.json"
            e = GraphEdits()
            field = e.node("record_field", name="contents", ty="i32")
            state = e.node("record_type", name="opaque", fields=[field])
            param = e.node("parameter", name="input", ty=dict(record=state))
            value = e.node("record_get", value=e.read(param), field=field)
            offset = e.integer(1)
            public = e.function("report", [param], e.binary("add", value, offset))
            e.node("module", name="owner", functions=[public], exports=[public], opaque_records=[state])
            base = self.commit(graph, e)

            case = dict(kind="requirement", statement="A caller cannot construct opaque state",
                        targets=[public], inputs=[dict(record=state, fields={str(field): 0})],
                        expected_result=1)
            reply, invalid = call(self.binary, graph, "apply", dict(revision=1, edits=[
                dict(op="insert", node=case)]))
            self.assertTrue(reply["isError"], invalid)
            self.assertEqual(invalid["diagnostics"][0]["code"], "invalid_function_example")

            reply, changed = call(self.binary, graph, "apply", dict(revision=1, edits=[
                dict(op="replace", id=offset, node=dict(kind="i32", value=2))]))
            self.assertFalse(reply["isError"], changed)
            reply, evidence = call(self.binary, graph, "review", dict(
                section="equivalence", target=public, base_commit=base))
            self.assertFalse(reply["isError"], evidence)
            result = evidence["equivalence"]
            self.assertEqual(result["status"], "different", result)
            self.assertNotEqual(result["baseline_result"], result["candidate_result"])

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
    def test_table_bounds_and_cells_produce_native_witnesses(self):
        with TemporaryDirectory() as directory:
            graph = Path(directory).resolve() / "table.spg.json"
            e = GraphEdits()
            offset, = e.parameters(["offset"])
            values = [1, -(1 << 31), (1 << 31)-1]
            table = dict(kind="i32_table", index=e.read(offset), values=values, default=-9)
            expression = e.node(**table)
            function = e.function("lookup", [offset], expression)
            e.node("module", name="api", functions=[function], exports=[function])
            approved = self.commit(graph, e)
            review = dict(section="equivalence", target=function, base_commit=approved)
            for revision, candidate in enumerate((
                dict(table, values=[*values,42]),
                dict(table, default=-8),
                dict(table, values=[]),
            ), 1):
                edit = dict(op="replace", id=expression, node=candidate)
                reply, applied = call(self.binary, graph, "apply", dict(revision=revision, edits=[edit]))
                self.assertFalse(reply["isError"], applied)
                reply, report = call(self.binary, graph, "review", dict(review, revision=revision+1))
                self.assertFalse(reply["isError"], report)
                witness = report["equivalence"]
                self.assertEqual(witness["status"], "different", witness)
                index, = witness["inputs"]
                will_read = candidate["values"]
                self.assertEqual(witness["baseline_result"], values[index] if 0 <= index < len(values) else -9)
                self.assertEqual(witness["candidate_result"],
                                 will_read[index] if 0 <= index < len(will_read) else candidate["default"])
                self.assertNotEqual(witness["baseline_result"], witness["candidate_result"])

    def test_empty_table_cannot_hide_an_unsupported_index(self):
        with TemporaryDirectory() as directory:
            graph = Path(directory).resolve() / "table.spg.json"
            e = GraphEdits()
            condition = e.node("bool", value=False)
            loop = e.node("while", condition=condition, body=e.node("block", statements=[]))
            counter = e.node("function", name="index", params=[], returns="i32",
                             body=e.node("block", statements=[loop]), result=e.integer(0))
            index = e.node("call", function=counter, args=[])
            table = e.node("i32_table", index=index, values=[], default=-9)
            function = e.function("empty", [], table)
            e.node("module", name="api", functions=[counter,function], exports=[function])
            approved = self.commit(graph, e)
            reply, report = call(self.binary, graph, "review",
                                 dict(section="equivalence", base_commit=approved, target=function))
            self.assertFalse(reply["isError"], report)
            self.assertEqual(report["equivalence"], dict(status="unsupported", side="baseline", node=loop,
                                                         reason="unsupported_statement"))

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
    def test_byte_traversal_only_assumes_reachable_octet_values(self):
        with TemporaryDirectory() as directory:
            graph = Path(directory).resolve() / "fold.spg.json"
            e = GraphEdits()
            position, value = e.parameters(("state","value"))
            direct = e.function("direct", [position,value], e.binary("add", e.read(position), e.read(value)))
            position, value = e.parameters(("state","value"))
            narrowed = e.function("narrowed", [position,value],
                                   e.binary("add", e.read(position), low_byte(e,e.read(value))))
            public, invocation, call_node, increment = e.byte_fold("accumulate", direct)
            e.node("module", name="api", functions=[direct,narrowed,public], exports=[public])
            approved = self.commit(graph, e)
            condition = dict(op="insert", node=dict(kind="requirement", statement="Preserve every byte sequence",
                             targets=[public], retained=True, preserve_result_from=approved))
            change = dict(op="replace", id=invocation, node=dict(call_node, function=narrowed))
            reply, result = call(self.binary, graph, "apply", dict(revision=1, verify=True, edits=[change,condition]))
            self.assertFalse(reply["isError"], result)
            self.assertEqual(len(result["verified_result_equivalence"]), 1)
            before = graph.read_bytes()
            skip = dict(op="replace", id=increment, node=dict(kind="size", value=2))
            reply, result = call(self.binary, graph, "apply", dict(revision=2, verify=True, edits=[skip]))
            self.assertTrue(reply["isError"], result)
            issue, = result["diagnostics"]
            self.assertEqual(issue["code"], "result_equivalence_unresolved")
            self.assertEqual(issue["result_equivalence"]["side"], "candidate")
            self.assertEqual(issue["result_equivalence"]["reason"], "byte_traversal_not_supported")
            self.assertEqual(graph.read_bytes(), before)

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
    def test_one_byte_per_view_is_evidence_only_when_it_distinguishes_walks(self):
        with TemporaryDirectory() as directory:
            graph = Path(directory).resolve() / "views.spg.json"
            edits = GraphEdits()
            state, octet = edits.parameters(("state", "octet"))
            step = edits.function("sum_byte", [state, octet],
                                  edits.binary("add", edits.read(state), edits.read(octet)))
            fold, _, _, _ = edits.byte_fold("sum_view", step)
            seed, = edits.parameters(["seed"])
            first = edits.node("parameter", name="first", ty="byte_view")
            second = edits.node("parameter", name="second", ty="byte_view")
            first_view, second_view = edits.read(first), edits.read(second)
            inner = edits.node("call", function=fold, args=[edits.read(seed), first_view])
            outer = edits.node("call", function=fold, args=[inner, second_view])
            target = edits.function("sum_two_views", [seed, first, second], outer)
            edits.node("module", name="api", functions=[step, fold, target], exports=[target])
            approved = self.commit(graph, edits)
            swap = [dict(op="replace", id=first_view, node=dict(kind="read", binding=second)),
                    dict(op="replace", id=second_view, node=dict(kind="read", binding=first))]
            reply, applied = call(self.binary, graph, "apply", dict(revision=1, edits=swap))
            self.assertFalse(reply["isError"], applied)
            review = dict(section="equivalence", base_commit=approved, target=target)
            reply, report = call(self.binary, graph, "review", review)
            self.assertFalse(reply["isError"], report)
            self.assertEqual(report["equivalence"], dict(status="unsupported", side="candidate", node=target,
                                                          reason="different_byte_walk_order"))

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
    def test_counterexample_matches_shift_width_sign_and_native_branches(self):
        with TemporaryDirectory() as directory:
            graph = Path(directory).resolve() / "program.spg.json"
            e = GraphEdits()
            word, shift = e.parameters(("word","shift"))
            wide = e.node("parameter",name="wide",ty="size")
            enabled = e.node("parameter",name="enabled",ty="bool")
            advanced = e.binary("size_add",e.read(wide),e.node("size",value="18446744073709551615"))
            truncated = e.node("size_low_i32",value=advanced)
            selection = e.node("let",name="result",ty="i32",value=truncated)
            left,right = e.read(word),e.read(shift)
            operation = e.binary("rotate_left",left,right)
            change = e.node("set",binding=selection,value=operation)
            signed_negative = e.binary("less_than",e.read(word),e.integer(0))
            condition = e.binary("and",e.read(enabled),signed_negative)
            branch = e.node("if",condition=condition,then_block=e.node("block",statements=[change]),
                            else_block=e.node("block",statements=[]))
            function = e.node("function",name="step",params=[word,shift,wide,enabled],returns="i32",
                              body=e.node("block",statements=[selection,branch]),result=e.read(selection))
            e.node("module",name="scalar",functions=[function],exports=[function])
            base = self.commit(graph,e)

            arguments = dict(base_commit=base,section="equivalence",target=function)
            reply, result = call(self.binary,graph,"review",arguments)
            self.assertFalse(reply["isError"],result)
            self.assertEqual(result["equivalence"],dict(status="equivalent"))
            replace = dict(op="replace",id=operation,node=dict(kind="binary",op="logical_shift_right",
                                                                left=left,right=right))
            reply, applied = call(self.binary,graph,"apply",dict(revision=1,edits=[replace]))
            self.assertFalse(reply["isError"],applied)
            reply, result = call(self.binary,graph,"review",dict(arguments,revision=2))
            self.assertFalse(reply["isError"],result)
            witness = result["equivalence"]
            self.assertEqual(witness["status"],"different",witness)
            word_value, shift_value, wide_value, enabled_value = witness["inputs"]
            self.assertTrue(enabled_value)
            self.assertLess(word_value,0)
            self.assertEqual(set(wide_value),{"size"})
            bits = word_value & 0xffffffff
            shift_mod = shift_value & 31
            rotated = ((bits << shift_mod) | (bits >> (32-shift_mod))) & 0xffffffff
            self.assertEqual(witness["baseline_result"] & 0xffffffff,rotated)
            self.assertEqual(witness["candidate_result"] & 0xffffffff,bits >> shift_mod)

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"),"requires Z3")
    def test_internal_records_project_values_by_field_identity(self):
        with TemporaryDirectory() as directory:
            graph = Path(directory).resolve() / "program.spg.json"
            e = GraphEdits()
            flag = e.node("record_field",name="flag",ty="bool")
            narrow = e.node("record_field",name="narrow",ty="i32")
            wide = e.node("record_field",name="wide",ty="size")
            record = e.node("record_type",name="Options",fields=[flag,narrow,wide])
            unit = e.node("record_type",name="Unit",fields=[])
            incoming = e.node("parameter",name="source",ty=dict(record=record))
            empty = e.node("parameter",name="unit",ty=dict(record=unit))
            forward = e.node("function",name="forward",params=[incoming,empty],returns=dict(record=record),
                             body=e.node("block",statements=[]),result=e.read(incoming))
            left, = e.parameters(("left",))
            enabled = e.node("parameter",name="enabled",ty="bool")
            right = e.node("parameter",name="right",ty="size")
            read_flag = e.read(enabled)
            arg = e.node("record_value",record=record,fields=[dict(field=wide,value=e.read(right)),
                         dict(field=flag,value=read_flag),dict(field=narrow,value=e.read(left))])
            empty_value = e.node("record_value",record=unit,fields=[])
            copied = e.node("call",function=forward,args=[arg,empty_value])
            options = e.node("let",name="options",ty=dict(record=record),value=copied)
            fallback = e.node("record_get",value=e.read(options),field=wide)
            selected = e.node("let",name="selected",ty="i32",value=e.node("size_low_i32",value=fallback))
            condition = e.node("record_get",value=e.read(options),field=flag)
            chosen = e.node("record_get",value=e.read(options),field=narrow)
            assign = e.node("set",value=chosen,binding=selected)
            branch = e.node("if",condition=condition,then_block=e.node("block",statements=[assign]),
                            else_block=e.node("block",statements=[]))
            root = e.node("function",name="read_options",params=[left,enabled,right],returns="i32",
                          body=e.node("block",statements=[options,selected,branch]),result=e.read(selected))
            e.node("module",name="api",exports=[root],functions=[root,forward])
            base = self.commit(graph,e)
            arguments = dict(base_commit=base,section="equivalence",target=root)

            reorder = dict(op="replace",id=record,node=dict(kind="record_type",name="Options",
                                                              fields=[wide,flag,narrow]))
            reply, result = call(self.binary,graph,"apply",dict(revision=1,edits=[reorder]))
            self.assertFalse(reply["isError"],result)
            reply, result = call(self.binary,graph,"review",arguments)
            self.assertFalse(reply["isError"],result)
            self.assertEqual(result["equivalence"],dict(status="equivalent"))

            discard = dict(op="replace",id=read_flag,node=dict(kind="bool",value=False))
            reply, result = call(self.binary,graph,"apply",dict(revision=2,edits=[discard]))
            self.assertFalse(reply["isError"],result)
            reply, result = call(self.binary,graph,"review",arguments)
            self.assertFalse(reply["isError"],result)
            witness = result["equivalence"]
            self.assertEqual(witness["status"],"different",witness)
            ordinary, chosen, large = witness["inputs"]
            self.assertTrue(chosen)
            self.assertEqual(witness["baseline_result"],ordinary)
            self.assertEqual(witness["candidate_result"] & 0xffffffff,int(large["size"]) & 0xffffffff)
