"""Exercise checked inline storage for wide, nominal values in generated code."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import GraphEdits, call, regression_binary


class OwnedArrayTests(unittest.TestCase):
    binary = regression_binary()

    def test_sum_storage_preserves_payloads_and_checked_out_of_bounds_fallback(self):
        with TemporaryDirectory() as temporary:
            graph = Path(temporary) / "array.spg.json"
            e = GraphEdits()
            some = e.node("sum_variant", name="some", payload="size")
            empty = e.node("sum_variant", name="empty")
            option = e.node("sum_type", name="Result", variants=[some, empty])
            ty = {"sum": option}

            def none():
                return e.node("sum_value", sum=option, variant=empty)

            index = e.node("parameter", name="index", ty="i32")
            amount = e.node("parameter", name="amount", ty="size")
            saved = e.node("let", name="saved", ty="bool", value=e.node("bool", value=False))
            array = e.node("array", name="data", ty=ty, elements=[none()], repeat=3, inline=True)
            value = e.node("sum_value", sum=option, variant=some, payload=e.read(amount))
            store = e.node("store_element", array=array, index=e.read(index), value=value, status=saved)
            result = e.node("load_element", array=array, index=e.read(index), otherwise=none())
            function = e.node("function", name="store_and_read", params=[index, amount], returns=ty,
                              body=e.node("block", statements=[array, saved, store]), result=result)
            e.node("module", name="storage", functions=[function], exports=[function])
            for selected in (-1, 0, 1, 2, 3, 2**31-1):
                size = {"size": str(2**64-1)}
                expected = dict(sum=option, variant=empty)
                if 0 <= selected < 3:
                    expected = dict(sum=option, variant=some, payload=size)
                e.node("requirement", statement="Store only into an existing cell with the declared type",
                       targets=[function], retained=True, inputs=[selected, size], expected_result=expected)
            e.commit(self.binary, graph)
            reply, report = call(self.binary, graph, "verify", dict(strict=True, summary=True))
            self.assertFalse(reply["isError"], report)
            self.assertEqual(report["native_checks"], 6)

    def test_inline_capacity_is_the_total_declared_storage_in_one_activation(self):
        with TemporaryDirectory() as temporary:
            graph = Path(temporary) / "bound.spg.json"
            e = GraphEdits()
            fields = [e.node("record_field", name=f"v{i}", ty="size") for i in range(16)]
            record = e.node("record_type", name="Wide", fields=fields)
            ty = {"record": record}

            def initializer(edits):
                values = [dict(field=field, value=edits.node("size", value=0)) for field in fields]
                return edits.node("record_value", record=record, fields=values)

            arrays = [e.node("array", name=name, ty=ty, elements=[initializer(e)], repeat=256, inline=True)
                      for name in ("first", "second")]
            body = e.node("block", statements=arrays)
            e.node("function", name="allocate", params=[], returns="i32", body=body, result=e.integer(0))
            e.commit(self.binary, graph)
            original = graph.read_bytes()
            add = GraphEdits(revision=1, next_id=e.next_id)
            small = add.node("array", name="small", ty=ty,
                             elements=[initializer(add)], repeat=1, inline=True)
            changes = [*add.requests[1:],
                       dict(op="replace", id=body, node=dict(kind="block", statements=[*arrays, small]))]
            reply, report = call(self.binary, graph, "apply", dict(revision=1, edits=changes))
            self.assertTrue(reply["isError"], report)
            self.assertEqual(report["diagnostics"][0]["code"], "inline_array_bytes_limit")
            self.assertEqual(graph.read_bytes(), original)
