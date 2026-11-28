"""Verify approved properties independently of an implementation's history."""

import os
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from benchmarks.native.native_format import library_name
from benchmarks.support import GraphEdits, call, regression_binary
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.compatibility.qoi.qoi_module_proofs import checkpoint
from benchmarks.compatibility.qoi.qoi_record_proof import checked


@unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
class PostconditionTests(unittest.TestCase):
    binary = regression_binary()

    def test_byte_projection_requires_all_high_bits_to_be_unobservable(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / "projection.spg.json"
            e = GraphEdits()
            raw, = e.parameters(["raw"])
            shift_count, rotate_count = e.integer(8), e.integer(8)
            high = e.binary("logical_shift_right", e.read(raw), shift_count)
            restored = e.binary("rotate_left", high, rotate_count)
            normalize = e.function("byte_value", [raw], e.binary("subtract", e.read(raw), restored))

            def normal_call(parameter):
                source = e.read(parameter)
                return source, e.node("call", function=normalize, args=[source])

            left, right, answer = e.parameters(["left", "right", "result"])
            expected = e.binary("add", normal_call(left)[1], normal_call(right)[1])
            predicate = e.node("function", name="match_byte_sum", params=[left, right, answer], returns="bool",
                               body=e.node("block", statements=[]),
                               result=e.binary("equal", expected, e.read(answer)))
            left, right = e.parameters(["left", "right"])
            left_read, left_call = normal_call(left)
            target = e.function("byte_sum", [left, right], e.binary("add", left_call, normal_call(right)[1]))
            e.node("module", name="api", functions=[normalize, predicate, target], exports=[predicate, target])
            e.node("c_export", symbol="byte_sum", function=target, arity=2)
            e.commit(self.binary, graph)
            git(root, "init", "--quiet")
            baseline = checkpoint(graph, "Approve the byte-normalized sum")
            checked(self.binary, graph, "apply", dict(revision=1, verify=True, edits=[
                dict(op="insert", node=dict(kind="requirement", statement="Keep the approved byte sum",
                    targets=[target], retained=True, postcondition=dict(commit=baseline, predicate=predicate))),
            ]))
            previous = graph.read_bytes()
            output = library_name("byte_sum")
            wider = [dict(op="replace", id=node, node=dict(kind="i32", value=9))
                     for node in (shift_count, rotate_count)]
            bypassed = [dict(op="replace", id=left_call, node=dict(kind="read", binding=left)),
                        dict(op="remove", id=left_read)]
            for edits in (wider, bypassed):
                reply, rejection = call(self.binary, graph, "deliver", dict(
                    revision=2, edits=edits, output=output, artifact="dylib"))
                self.assertTrue(reply["isError"], rejection)
                diagnostic, = rejection["diagnostics"]
                self.assertEqual(diagnostic["code"], "postcondition_failed")
                witness = diagnostic["postcondition"]
                self.assertEqual(witness["status"], "violated")
                inputs = witness["inputs"]
                self.assertTrue(any(value != value & 255 for value in inputs), witness)
                self.assertNotEqual(witness["result"], sum(value & 255 for value in inputs))
                self.assertEqual(graph.read_bytes(), previous)
                self.assertFalse((root / output).exists())

    def test_derived_exception_preserves_each_named_result_field(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / "record-compatibility.spg.json"
            edits = GraphEdits()
            left = edits.node("record_field", name="left", ty="i32")
            right = edits.node("record_field", name="right", ty="i32")
            record = edits.node("record_type", name="Pair", fields=[left, right])
            first, second = edits.integer(3), edits.integer(7)
            values = [dict(field=left, value=first), dict(field=right, value=second)]
            result = edits.node("record_value", record=record, fields=values)
            [argument] = edits.parameters(["actual_result"])
            target = edits.node("function", name="pair", params=[argument],
                                returns=dict(record=record), result=result,
                                body=edits.node("block", statements=[]))
            [param] = edits.parameters(["value"])
            guard = edits.node("function", name="allowed", params=[param], returns="bool",
                               body=edits.node("block", statements=[]),
                               result=edits.binary("equal", edits.read(param), edits.integer(0)))
            edits.node("module", name="api", functions=[target, guard], exports=[target])
            edits.commit(self.binary, graph)
            git(root, "init", "--quiet")
            derive = dict(op="derive_compatibility_predicate", function=target, except_when=guard,
                          name="keep_pair")
            old = graph.read_bytes()
            reply, invalid = call(self.binary, graph, "apply", dict(revision=1, edits=[
                dict(derive, except_when=target),
            ]))
            self.assertTrue(reply["isError"])
            self.assertEqual(invalid["diagnostics"][0]["code"], "invalid_compatibility_exception")
            self.assertEqual(graph.read_bytes(), old)
            created = checked(self.binary, graph, "apply", dict(revision=1, edits=[derive]))
            predicate = created["inserted"][0]["id"]
            approved = checkpoint(graph, "Approve a named result pair")
            check = dict(section="postcondition", base_commit=approved, target=target, base_predicate=predicate)
            self.assertEqual(checked(self.binary, graph, "review", check)["postcondition"],
                             dict(status="satisfied"))

            swapped = [dict(field=left, value=second), dict(field=right, value=first)]
            checked(self.binary, graph, "apply", dict(revision=2, edits=[
                dict(op="replace", id=result, node=dict(kind="record_value", record=record, fields=swapped)),
            ]))
            witness = checked(self.binary, graph, "review", check)["postcondition"]
            self.assertEqual(witness["status"], "violated")
            self.assertNotEqual(witness["inputs"], [0])
            self.assertEqual(witness["result"], dict(record=record, fields={str(left):7, str(right):3}))

    def test_approved_predicate_allows_distinct_implementations_and_new_api(self):
        with TemporaryDirectory() as directory:
            graph = Path(directory).resolve() / "new.spg.json"
            e = GraphEdits()
            original,result = e.parameters(("original","result"))
            check = e.binary("and",
                e.binary("less_than",e.integer(-1),e.read(result)),
                e.binary("less_than",e.read(result),e.integer(10)))
            predicate = e.node("function",name="decimal_digit",params=[original,result],returns="bool",
                               body=e.node("block",statements=[]),result=check)
            wrong = e.function("wrong_type",[],e.integer(3))
            rules = [predicate,wrong]
            e.node("module",name="contracts",functions=rules,exports=rules)
            e.commit(self.binary,graph)
            git(graph.parent,"init","--quiet")
            reference = checkpoint(graph,"Approve valid decimal representations before building an API")

            addition = GraphEdits(revision=1,next_id=e.next_id)
            value = addition.integer(3)
            argument, = addition.parameters(["argument"])
            target = addition.function("decimal",[argument],value)
            addition.node("module",name="api",functions=[target],exports=[target])
            checked(self.binary,graph,"apply",dict(revision=1,edits=addition.requests[1:]))
            review = dict(section="postcondition",base_commit=reference,target=target,base_predicate=predicate)
            self.assertEqual(checked(self.binary,graph,"review",review)["postcondition"],dict(status="satisfied"))

            def change(revision, replacement):
                checked(self.binary,graph,"apply",dict(revision=revision,
                    edits=[dict(op="replace",id=value,node=dict(kind="i32",value=replacement))]))

            change(2,7)
            self.assertEqual(checked(self.binary,graph,"review",review)["postcondition"],dict(status="satisfied"))
            change(3,10)
            report = checked(self.binary,graph,"review",review)
            self.assertEqual(report["base_predicate"],predicate)
            self.assertEqual(report["postcondition"]["status"],"violated")
            self.assertEqual(report["postcondition"]["result"],10)
            incompatible = checked(self.binary,graph,"review",dict(review,base_predicate=wrong))
            self.assertEqual(incompatible["postcondition"]["reason"],"postcondition_signature_mismatch")
            reply, refused = call(self.binary,graph,"review",dict(review,base_commit="HEAD"))
            self.assertTrue(reply["isError"],refused)

    def test_an_empty_model_can_witness_a_false_postcondition(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / "empty.spg.json"
            e = GraphEdits()
            record = e.node("record_type",name="Empty",fields=[])
            value = e.node("record_value",record=record,fields=[])
            target = e.node("function",name="make",params=[],returns=dict(record=record),
                            body=e.node("block",statements=[]),result=value)
            result = e.node("parameter",name="result",ty=dict(record=record))
            predicate = e.node("function",name="denied",params=[result],returns="bool",
                               body=e.node("block",statements=[]),result=e.node("bool",value=False))
            e.node("module",name="api",functions=[target,predicate],exports=[target,predicate])
            e.commit(self.binary,graph)
            git(root,"init","--quiet")
            reference = checkpoint(graph,"Record the test condition")
            review = dict(section="postcondition",base_commit=reference,target=target,base_predicate=predicate)
            found = checked(self.binary,graph,"review",review)["postcondition"]
            self.assertEqual(found,dict(status="violated",inputs=[],result=dict(record=record,fields={})))
            with patch.dict(os.environ,{"MIZUME_Z3":str(root/"unavailable")}):
                unresolved = checked(self.binary,graph,"review",review)["postcondition"]
            self.assertEqual(unresolved,dict(status="inconclusive",reason="solver_unavailable"))
