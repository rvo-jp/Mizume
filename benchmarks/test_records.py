"""Exercise nominal record values through the Kernel and native code generator."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from api_migration import GraphEdits, ROOT
from literal_repair_replay import call


class RecordTests(unittest.TestCase):
    binary = ROOT / "target/release/coctra"

    def test_field_identity_survives_layout_order_changes(self):
        with TemporaryDirectory() as tmp:
            graph = Path(tmp) / "records.spg.json"
            e = GraphEdits()
            status = e.node("record_field", name="status", ty="i32")
            consumed = e.node("record_field", name="consumed", ty="size")
            complete = e.node("record_field", name="complete", ty="bool")
            record = e.node("record_type", name="Details", fields=[status, consumed, complete])
            ty = {"record": record}
            unrelated = e.node("record_field", name="status", ty="i32")
            e.node("record_type", name="Other", fields=[unrelated])
            count = "9007199254740993"
            fields = [{"field": consumed,"value": e.node("size", value=count)},
                      {"field": complete,"value": e.node("bool", value=True)},
                      {"field": status,"value": e.integer(3)}]
            build_record = e.node("record_value", record=record, fields=fields)
            make = e.node("function", name="make", params=[], body=e.node("block", statements=[]),
                          result=build_record, returns=ty)

            explain = e.node("parameter", name="value", ty=ty)
            read_field = e.node("record_get", value=e.read(explain), field=status)
            decode_status = e.function("status_value", [explain], read_field)

            def projection(name, field, result_type):
                binding = e.node("let", name="value", ty=ty, value=e.node("call", function=make, args=[]))
                get = e.node("record_get", value=e.read(binding), field=field)
                return e.node("function", name=name, params=[], body=e.node("block", statements=[binding]),
                              result=get, returns=result_type)

            read_size = projection("read_size", consumed, "size")
            read_boolean = projection("read_boolean", complete, "bool")
            adapted = e.function("read_status", [], e.node("call", function=decode_status,
                                 args=[e.node("call", function=make, args=[])]))
            exports = [adapted, read_size, read_boolean]
            e.node("module", name="api", functions=[make, decode_status, *exports], exports=exports)
            checks = [e.node("requirement", statement="Read the declared field", targets=[function],
                             expected_result=result, retained=True)
                      for function, result in zip(exports, (3, {"size":count}, True), strict=True)]
            e.commit(self.binary, graph)
            original = graph.read_bytes()
            base = graph.with_name("base.spg.json")
            base.write_bytes(original)

            reply, verified = call(self.binary, graph, "verify", {})
            self.assertFalse(reply["isError"], verified)
            self.assertTrue(all(row["passed"] for row in verified["function_checks"]))
            _, overview = call(self.binary, graph, "overview", {})
            summary = next(row for row in overview["roots"] if row["id"] == record)
            self.assertEqual(summary, {"id":record,"name":"Details","kind":"record_type","field_count":3})

            nodes = json.loads(original)["nodes"]
            reordered = {"kind":"record_type","name":"Details","fields":[complete, status, consumed]}
            reply, changed = call(self.binary, graph, "apply", {"revision":1,"verify":True,"edits":[
                {"op":"replace","id":record,"node":reordered},
            ]})
            self.assertFalse(reply["isError"], changed)
            self.assertEqual(changed["verified_requirements"], checks)
            reply, review = call(self.binary, graph, "review", {"base":base.name,"section":"prior_summary",
                                 "example_scope":"affected","compare_baseline":True})
            self.assertFalse(reply["isError"], review)
            self.assertEqual(review["baseline_comparison"]["passes_in_both"], 3)
            self.assertEqual(review["example_scope"]["outside_impact"], 0)

            edited = graph.read_bytes()
            for target, node, code in (
                (read_field, {**nodes[str(read_field)],"field":unrelated}, "invalid_record_access"),
                (build_record, {**nodes[str(build_record)],"fields":[*fields[:2], {"field":complete,"value":fields[2]["value"]}]},
                 "invalid_record_value"),
                (status, {**nodes[str(status)],"ty":{"record":record}}, "invalid_record_field"),
                (explain, {**nodes[str(explain)],"ty":{"record":status}}, "invalid_record_type"),
            ):
                reply, refused = call(self.binary, graph, "apply", {"revision":2,"edits":[
                    {"op":"replace","id":target,"node":node},
                ]})
                self.assertTrue(reply["isError"], refused)
                self.assertIn(code, [diagnostic["code"] for diagnostic in refused["diagnostics"]])
                self.assertEqual(graph.read_bytes(), edited)

    def test_field_initializers_follow_operation_order(self):
        with TemporaryDirectory() as tmp:
            graph = Path(tmp) / "records.spg.json"
            e = GraphEdits()
            first = e.node("record_field", name="first", ty="bool")
            second = e.node("record_field", name="second", ty="bool")
            record = e.node("record_type", name="Flags", fields=[first, second])
            target = e.node("parameter", name="destination", ty="byte_output")

            def write(byte):
                return e.node("view_write_byte", view=e.read(target),
                              index=e.node("size", value=0), value=e.integer(byte))

            flags = e.node("record_value", record=record, fields=[
                {"field": second, "value": write(66)}, {"field": first, "value": write(65)},
            ])
            result = e.node("record_get", value=flags, field=first)
            function = e.node("function", name="initialize", params=[target], returns="bool",
                              body=e.node("block", statements=[]), result=result)
            e.node("module", name="api", functions=[function], exports=[function])
            e.node("requirement", statement="Evaluate the second field then the first", targets=[function],
                   inputs=[{"output":{"initial":[0],"expected":[65]}}], expected_result=True)
            e.commit(self.binary, graph)
            reply, verified = call(self.binary, graph, "verify", {})
            self.assertFalse(reply["isError"], verified)
            checked, = verified["function_checks"]
            self.assertTrue(checked["passed"], checked)
