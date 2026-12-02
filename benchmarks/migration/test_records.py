"""Exercise nominal record values through the Kernel and native code generator."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import GraphEdits, call, regression_binary


class RecordTests(unittest.TestCase):
    binary = regression_binary()

    def test_pack_parameters_keeps_binary64_and_sum_examples(self):
        with TemporaryDirectory() as tmp:
            graph = Path(tmp) / "owned.spg.json"
            e = GraphEdits()
            absent = e.node("sum_variant", name="missing")
            known = e.node("sum_variant", name="known", payload="size")
            amount = e.node("sum_type", name="OptionalAmount", variants=[absent, known])
            rate_type = "f64"
            amount_type = {"sum": amount}
            rate_field = e.node("record_field", name="rate", ty=rate_type)
            amount_field = e.node("record_field", name="amount", ty=amount_type)
            report = e.node("record_type", name="Report", fields=[amount_field, rate_field])
            rate = e.node("parameter", name="rate", ty=rate_type)
            value = e.node("parameter", name="amount", ty=amount_type)
            output = e.node("record_value", record=report, fields=[
                {"field": rate_field, "value": e.read(rate)},
                {"field": amount_field, "value": e.read(value)},
            ])
            function = e.node("function", name="report", params=[rate, value], returns={"record": report},
                              body=e.node("block", statements=[]), result=output)
            e.node("module", name="billing", functions=[function], exports=[function])
            fields = [
                ({"f64": {"bits": "9223372036854775808"}},
                 {"sum": amount, "variant": known, "payload": {"size": "18446744073709551615"}}),
                ({"f64": {"bits": 0}}, {"sum": amount, "variant": absent}),
            ]
            expected_records = []
            for rate_value, amount_value in fields:
                expected = {"record": report, "fields": {
                    str(rate_field): rate_value, str(amount_field): amount_value,
                }}
                expected_records.append(expected)
                e.node("requirement", targets=[function], retained=True,
                       statement="Keep the exact report values", inputs=[rate_value, amount_value],
                       expected_result=expected)
            e.commit(self.binary, graph)
            reply, result = call(self.binary, graph, "apply", {"revision": 1, "verify": True, "edits": [{
                "op": "pack_parameters", "function": {"module": "billing", "name": "report"},
                "variant": "report_packed", "name": "values", "caller_modules": [],
                "pack": {"start": 0, "record": report}, "inherit_examples": True,
            }]})
            self.assertFalse(reply["isError"], result)
            packed, = result["refactorings"]
            self.assertEqual(packed["inherited_examples"], 2)
            self.assertEqual(len(result["verified_requirements"]), 4)
            nodes = json.loads(graph.read_bytes())["nodes"]
            copied = [node for node in nodes.values() if node["kind"] == "requirement"
                      and node["targets"] == [packed["variant"]]]
            self.assertCountEqual([node["inputs"][0] for node in copied], expected_records)
            self.assertCountEqual([node["expected_result"] for node in copied], expected_records)

    def test_pack_parameters_rejects_collapsing_the_borrow_source(self):
        with TemporaryDirectory() as tmp:
            graph = Path(tmp) / "borrow.spg.json"
            e = GraphEdits()
            start, count = e.parameters(("start", "count"))
            data = e.node("parameter", name="data", ty="byte_view")
            start_field = e.node("record_field", name="start", ty="i32")
            count_field = e.node("record_field", name="count", ty="i32")
            borrowed_count = e.node("record_field", name="count", ty="i32")
            data_field = e.node("record_field", name="data", ty="byte_view")
            owned = e.node("record_type", name="Window", fields=[start_field, count_field])
            borrowed = e.node("record_type", name="BorrowedWindow", fields=[borrowed_count, data_field])
            function = e.node("function", name="source", params=[start, count, data], returns="byte_view",
                              borrows_from=data, body=e.node("block", statements=[]), result=e.read(data))
            e.node("module", name="sources", functions=[function], exports=[function])
            e.commit(self.binary, graph)
            before = graph.read_bytes()
            pack = {"op": "pack_parameters", "function": {"module": "sources", "name": "source"},
                    "variant": "source_packed", "name": "window", "caller_modules": []}
            reply, failure = call(self.binary, graph, "apply", {"revision": 1, "edits": [
                dict(pack, pack={"start": 1, "record": borrowed}),
            ]})
            self.assertTrue(reply["isError"], failure)
            self.assertEqual(failure["diagnostics"][0]["code"], "invalid_parameter_pack")
            self.assertEqual(graph.read_bytes(), before)
            reply, success = call(self.binary, graph, "apply", {"revision": 1, "edits": [
                dict(pack, pack={"start": 0, "record": owned}),
            ]})
            self.assertFalse(reply["isError"], success)
            nodes = json.loads(graph.read_bytes())["nodes"]
            variant = nodes[str(success["refactorings"][0]["variant"])]
            self.assertEqual(variant["borrows_from"], variant["params"][1])

    def test_nested_record_examples_relocate_and_observe_only_selected_fields(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            e = GraphEdits()
            variant = e.node("choice_variant", name="found", code=7)
            choice = e.node("choice_type", name="Status", variants=[variant])
            wide = e.node("record_field", name="wide", ty="size")
            status = e.node("record_field", name="status", ty={"choice": choice})
            inner = e.node("record_type", name="Inner", fields=[status, wide])
            left = e.node("record_field", name="left", ty={"record": inner})
            right = e.node("record_field", name="right", ty={"record": inner})
            empty = e.node("record_type", name="Empty", fields=[])
            tag = e.node("record_field", name="tag", ty={"record": empty})
            outer = e.node("record_type", name="Outer", fields=[tag, right, left])
            parameter = e.node("parameter", name="input", ty={"record": outer})
            select = e.node("record_get", value=e.read(parameter), field=right)
            result = e.node("record_update", record=outer, base=e.read(parameter),
                            fields=[dict(field=left, value=select)])
            function = e.node("function", name="replace_left", params=[parameter], returns={"record": outer},
                              body=e.node("block", statements=[]), result=result)
            e.node("module", name="values", functions=[function], exports=[function])

            def value(amount):
                return dict(record=inner, fields={str(wide): {"size": str(amount)},
                                                  str(status): {"choice": choice, "variant": variant}})

            report = value(2**64 - 1)
            inputs = [dict(record=outer, fields={str(left): value(5), str(right): report,
                                                 str(tag): dict(record=empty, fields={})})]
            expected = dict(record=outer, fields={str(left): report})
            example = dict(kind="requirement", statement="The selected result keeps its nominal fields",
                           targets=[function], retained=True, inputs=inputs, expected_result=expected)
            graph = root / "examples.spg.json"
            e.commit(self.binary, graph)
            before = graph.read_bytes()
            missing = dict(record=inner, fields={str(wide): {"size": 4}})
            wrong = dict(record=inner, fields={str(wide): False, str(status): report["fields"][str(status)]})
            for invalid in (missing, wrong):
                partial = [dict(record=outer, fields=dict(inputs[0]["fields"], **{str(right): invalid}))]
                issue, result = call(self.binary, graph, "apply", dict(revision=1, verify=True,
                                     edits=[dict(op="insert", node=dict(example, inputs=partial))]))
                self.assertTrue(issue["isError"], result)
                self.assertEqual(result["diagnostics"][0]["code"], "invalid_function_example")
                self.assertEqual(graph.read_bytes(), before)

            reply, accepted = call(self.binary, graph, "apply", dict(revision=1, verify=True,
                                   edits=[dict(op="insert", node=example)]))
            self.assertFalse(reply["isError"], accepted)
            self.assertEqual(accepted["verified_requirements"], [e.next_id])
            reply, evidence = call(self.binary, graph, "verify", {})
            self.assertFalse(reply["isError"], evidence)
            observation, = evidence["function_checks"]
            self.assertEqual(observation["actual"], expected)

            # A component's entry must be an executable, separate from the public value API.
            cli = GraphEdits(revision=2, next_id=e.next_id + 1)
            entry = cli.function("run", [], cli.integer(0))
            cli.requests.append(dict(op="set_entry", entry=entry))
            cli.commit(self.binary, graph)
            component = root / "values.component.json"
            source = json.loads(graph.read_bytes())
            component.write_text(json.dumps(dict(format=1, dependencies=[], nodes=source["nodes"],
                                                 entry=source["entry"])))
            assembled = root / "assembled.spg.json"
            shift = GraphEdits()
            shift.node("record_type", name="Unrelated", fields=[])
            shift.commit(self.binary, assembled)
            reply, accepted = call(self.binary, assembled, "apply", dict(revision=1, verify=True,
                                  edits=[dict(op="assemble_component", component=component.name)]))
            self.assertFalse(reply["isError"], accepted)
            self.assertEqual(len(accepted["verified_requirements"]), 1)

    def test_module_update_protects_nested_public_layouts_and_opaque_values(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            original = root / "original.spg.json"
            e = GraphEdits()
            number = e.node("record_field", name="number", ty="i32")
            flag = e.node("record_field", name="flag", ty="bool")
            inner = e.node("record_type", name="Inner", fields=[number, flag])
            payload = e.node("record_field", name="payload", ty={"record": inner})
            outer = e.node("record_type", name="Outer", fields=[payload])
            inner_value = e.node("record_value", record=inner, fields=[dict(field=number, value=e.integer(9)),
                                    dict(field=flag, value=e.node("bool", value=True))])
            result = e.node("record_value", record=outer, fields=[dict(field=payload, value=inner_value)])
            function = e.node("function", name="report", params=[], returns={"record": outer},
                              body=e.node("block", statements=[]), result=result)
            module = e.node("module", name="reports", functions=[function], exports=[function])
            e.commit(self.binary, original)

            def pin(file):
                return dict(snapshot=file.name, sha256=sha256(file.read_bytes()).hexdigest())

            relayout = dict(op="replace", id=inner,
                            node=dict(kind="record_type", name="Inner", fields=[flag, number]))
            seal = dict(op="replace", id=module, node=dict(kind="module", name="reports", functions=[function],
                          exports=[function], opaque_records=[inner]))
            foreign = root / "client.spg.json"
            reply, result = call(self.binary, foreign, "apply", dict(revision=0, edits=[
                                 dict(op="import_module", module="reports", **pin(original))]))
            self.assertFalse(reply["isError"], result)
            before = foreign.read_bytes()
            for change in (relayout, seal):
                candidate = root / "candidate.spg.json"
                candidate.write_bytes(original.read_bytes())
                reply, result = call(self.binary, candidate, "apply", dict(revision=1, edits=[change]))
                self.assertFalse(reply["isError"], result)
                update = dict(op="update_module", module="reports", **{"from": pin(original), "to": pin(candidate)})
                reply, result = call(self.binary, foreign, "apply", dict(revision=1, edits=[update]))
                self.assertTrue(reply["isError"], result)
                self.assertEqual(result["diagnostics"][0]["code"], "module_api_changed")
                self.assertEqual(foreign.read_bytes(), before)

            # The last candidate has a public wrapper around an opaque record.
            expectation = dict(record=outer, fields={str(payload): dict(record=inner, fields={str(number):9})})
            example = dict(op="insert", node=dict(kind="requirement", statement="Observe private state",
                           targets=[function], expected_result=expectation, retained=True))
            before = candidate.read_bytes()
            reply, result = call(self.binary, candidate, "apply", dict(revision=2, edits=[example]))
            self.assertTrue(reply["isError"], result)
            self.assertEqual(result["diagnostics"][0]["code"], "invalid_function_example")
            self.assertEqual(candidate.read_bytes(), before)
            example["node"].update(statement="Observe the public wrapper", expected_result=dict(record=outer, fields={}))
            reply, result = call(self.binary, candidate, "apply", dict(revision=2, verify=True, edits=[example]))
            self.assertFalse(reply["isError"], result)
            self.assertEqual(len(result["verified_requirements"]), 1)

    def test_record_layout_rejects_value_cycles_and_oversized_expansion(self):
        with TemporaryDirectory() as tmp:
            graph = Path(tmp) / "layout.spg.json"
            def reject(edits, code):
                reply, result = call(self.binary, graph, "apply", dict(revision=0, edits=edits.requests[1:]))
                self.assertTrue(reply["isError"], result)
                self.assertEqual(result["diagnostics"][0]["code"], code)
                self.assertFalse(graph.exists())

            e = GraphEdits()
            slot = e.node("record_field", name="child", ty={"record": 2})
            e.node("record_type", name="Cycle", fields=[slot])
            reject(e, "cyclic_record_type")
            e = GraphEdits()
            fields = [e.node("record_field", name=f"field{index}", ty="i32") for index in range(4097)]
            e.node("record_type", name="Flat", fields=fields)
            component = graph.with_name("flat.component.json")
            nodes = {str(i): edit["node"] for i, edit in enumerate(e.requests[1:], 1)}
            component.write_text(json.dumps(dict(format=1, nodes=nodes, entry=None)))
            reply, refusal = call(self.binary, graph, "apply", dict(revision=0, edits=[
                dict(op="assemble_component", component=component.name)]))
            self.assertTrue(reply["isError"], refusal)
            self.assertEqual(refusal["diagnostics"][0]["code"], "record_layout_limit")
            self.assertFalse(graph.exists())
            for width, depth in ((2, 13), (1, 17)):
                e = GraphEdits()
                record = e.node("record_type", name="Leaf", fields=[])
                for level in range(1, depth):
                    fields = [e.node("record_field", name=f"slot{index}", ty={"record": record})
                              for index in range(width)]
                    record = e.node("record_type", name=f"Level{level}", fields=fields)
                reject(e, "record_layout_limit")

    def test_pack_parameters_preserves_left_to_right_argument_evaluation(self):
        with TemporaryDirectory() as tmp:
            graph = Path(tmp) / "packed.spg.json"
            e = GraphEdits()
            left_field = e.node("record_field",name="left",ty="i32")
            right_field = e.node("record_field",name="right",ty="i32")
            record = e.node("record_type",name="Options",fields=[right_field,left_field])
            out = e.node("parameter",name="out",ty="byte_output")
            marker,value = e.parameters(("marker","value"))
            wrote = e.node("view_write_byte",view=e.read(out),index=e.node("size",value=0),value=e.read(marker))
            effect = e.node("let",name="written",ty="bool",value=wrote)
            tag = e.node("function",name="tag",params=[out,marker,value],returns="i32",
                         body=e.node("block",statements=[effect]),result=e.read(value))
            prefix,left,right,suffix = e.parameters(("prefix","left","right","suffix"))
            output = e.node("parameter",name="output",ty="byte_output")
            left_sum = e.binary("add",e.binary("multiply",e.read(prefix),e.integer(1000)),
                                e.binary("multiply",e.read(left),e.integer(10)))
            right_sum = e.binary("add",e.read(right),e.read(suffix))
            arguments = [prefix,left,right,suffix,output]
            legacy = e.function("legacy",arguments,e.binary("add",left_sum,right_sum))
            e.node("module",name="legacy_api",functions=[legacy,tag],exports=[legacy,tag])
            c_export = e.node("c_export",function=legacy,symbol="legacy",signature={
                "params":["i32","i32","i32","i32","mutable_bytes"],"returns":"i32"})

            location = e.node("parameter",name="location",ty="byte_output")
            writes = [e.node("call",function=tag,args=[e.read(location),e.integer(label),e.integer(number)])
                      for label,number in ((9,1),(13,2),(17,3))]
            callsite = e.node("call",function=legacy,args=[*writes,e.integer(4),e.read(location)])
            caller = e.function("caller",[location],callsite)
            department = e.node("module",name="migrate",functions=[caller],exports=[caller])
            e.node("requirement",statement="Call arguments write in order",targets=[caller],retained=True,
                   inputs=[dict(output=dict(initial=[0],expected=[17]))],expected_result=1027)
            for boundary in (legacy,c_export):
                e.node("requirement",statement="The old public signature returns 1027",targets=[boundary],
                       retained=True,inputs=[1,2,3,4,dict(output=dict(initial=[0],expected=[0]))],expected_result=1027)
            e.commit(self.binary,graph)
            baseline = graph.read_bytes()
            old_nodes = json.loads(baseline)["nodes"]
            pack = dict(op="pack_parameters",function={"module":"legacy_api","name":"legacy"},
                        variant="typed",name="options",pack=dict(start=1,record=record,fields=[left_field,right_field]),
                        caller_modules=[department],retain_delegation="The old entry builds Options",inherit_examples=True)
            invalid = {**pack,"pack":dict(pack["pack"],fields=[left_field,left_field])}
            reply, refused = call(self.binary,graph,"apply",dict(revision=1,edits=[invalid]))
            self.assertTrue(reply["isError"],refused)
            self.assertEqual(refused["diagnostics"][0]["code"],"invalid_parameter_pack")
            self.assertEqual(graph.read_bytes(),baseline)

            inferred = dict(pack,pack=dict(start=1,record=record))
            for incompatible in (dict(name="another",ty="i32"),dict(name="right",ty="bool")):
                change = dict(op="replace",id=right_field,node=dict(kind="record_field",**incompatible))
                reply, refused = call(self.binary,graph,"apply",dict(revision=1,edits=[change,inferred]))
                self.assertTrue(reply["isError"],refused)
                issue = refused["diagnostics"][0]
                self.assertEqual((issue["code"],issue["node"]),("no_matching_pack_field",right))
                self.assertEqual(graph.read_bytes(),baseline)

            reply, accepted = call(self.binary,graph,"apply",dict(revision=1,verify=True,edits=[inferred]))
            self.assertFalse(reply["isError"],accepted)
            packed, = accepted["refactorings"]
            self.assertEqual((packed["updated_calls"],packed["inherited_examples"]),(1,1))
            self.assertEqual(len(accepted["verified_requirements"]),4)
            candidate = graph.read_bytes()
            nodes = json.loads(candidate)["nodes"]
            self.assertEqual(nodes[str(packed["requirement"])]["delegation"]["pack"]["fields"],
                             [left_field,right_field])
            self.assertEqual(nodes[str(legacy)]["params"],arguments)
            self.assertEqual(nodes[str(c_export)],old_nodes[str(c_export)])
            call_after = nodes[str(callsite)]
            self.assertEqual(call_after["function"],packed["variant"])
            self.assertEqual(call_after["args"][0],writes[0])
            self.assertEqual(nodes[str(call_after["args"][1])]["fields"],
                             [dict(field=left_field,value=writes[1]),dict(field=right_field,value=writes[2])])

            forward = nodes[str(nodes[str(legacy)]["result"])]
            old_record = forward["args"][1]
            record_value = nodes[str(old_record)]
            reordered = dict(op="replace",id=old_record,
                             node=dict(record_value,fields=list(reversed(record_value["fields"]))))
            reply, equivalent = call(self.binary,graph,"apply",dict(revision=2,verify=True,edits=[reordered]))
            self.assertFalse(reply["isError"],equivalent)
            self.assertEqual(len(equivalent["verified_requirements"]),4)
            candidate = graph.read_bytes()
            swapped = [dict(field=item["field"],value=other["value"])
                       for item,other in zip(record_value["fields"],reversed(record_value["fields"]))]
            fault = dict(op="replace",id=old_record,node=dict(record_value,fields=swapped))
            reply, blocked = call(self.binary,graph,"apply",dict(revision=3,edits=[fault]))
            self.assertTrue(reply["isError"],blocked)
            self.assertEqual(blocked["diagnostics"][0]["code"],"delegation_mismatch")
            self.assertEqual(graph.read_bytes(),candidate)

    def test_record_input_uses_nominal_fields_and_review_refuses_removed_shape(self):
        with TemporaryDirectory() as tmp:
            graph = Path(tmp) / "record-input.spg.json"
            edits = GraphEdits()
            signed = edits.node("record_field", name="signed", ty="i32")
            flag = edits.node("record_field", name="flag", ty="bool")
            wide = edits.node("record_field", name="wide", ty="size")
            record = edits.node("record_type",name="Packet",fields=[wide,signed,flag])
            argument = edits.node("parameter",name="packet",ty={"record":record})
            public = edits.node("function",name="retain_packet",params=[argument],returns={"record":record},
                                body=edits.node("block",statements=[]),result=edits.read(argument))
            edits.node("module",name="inputs",functions=[public],exports=[public])
            values = {str(signed):-17,str(flag):True,str(wide):{"size":"18446744073709551612"}}
            example = dict(kind="requirement",statement="A record crosses the native input boundary",targets=[public],
                           retained=True,inputs=[dict(record=record,fields=values)],
                           expected_result=dict(record=record,fields={str(flag):True,str(wide):values[str(wide)]}))
            edits.commit(self.binary,graph)

            before = graph.read_bytes()
            missing = {key:value for key,value in values.items() if key != str(wide)}
            wrong_type = {**values,str(wide):False}
            for invalid in (missing,wrong_type):
                bad = dict(example,inputs=[dict(record=record,fields=invalid)])
                reply, refusal = call(self.binary,graph,"apply",dict(revision=1,verify=True,
                                       edits=[dict(op="insert",node=bad)]))
                self.assertTrue(reply["isError"],refusal)
                self.assertEqual(refusal["diagnostics"][0]["code"],"invalid_function_example")
                self.assertEqual(graph.read_bytes(),before)

            reply, accepted = call(self.binary,graph,"apply",dict(revision=1,verify=True,
                                   edits=[dict(op="insert",node=example)]))
            self.assertFalse(reply["isError"],accepted)
            condition, = accepted["verified_requirements"]
            base = graph.with_name("base.spg.json")
            base.write_bytes(graph.read_bytes())
            reorder = dict(op="replace",id=record,node=dict(kind="record_type",name="Packet",fields=[signed,flag,wide]))
            reply, accepted = call(self.binary,graph,"apply",dict(revision=2,verify=True,edits=[reorder]))
            self.assertFalse(reply["isError"],accepted)
            self.assertEqual(accepted["verified_requirements"],[condition])

            remove = [dict(op="set_requirement_retained",id=condition,retained=False),dict(op="remove",id=condition),
                      dict(op="replace",id=record,node=dict(kind="record_type",name="Packet",fields=[flag,wide])),
                      dict(op="remove",id=signed)]
            reply, accepted = call(self.binary,graph,"apply",dict(revision=3,edits=remove))
            self.assertFalse(reply["isError"],accepted)
            reply, comparison = call(self.binary,graph,"review",dict(base=base.name,section="prior_examples",
                                         compare_baseline=True,example_scope="affected"))
            self.assertFalse(reply["isError"],comparison)
            observed, = comparison["items"]
            self.assertEqual(observed["id"],condition)
            self.assertEqual(observed["status"],"not_run")
            self.assertEqual(observed["reason"],"incompatible_example")

    def test_expose_details_reuses_existing_evaluation_and_preserves_callers(self):
        with TemporaryDirectory() as tmp:
            graph = Path(tmp) / "records.spg.json"
            e = GraphEdits()
            old_field = e.node("record_field", name="legacy", ty="i32")
            arg_field = e.node("record_field", name="input", ty="i32")
            observed = e.node("record_field", name="observed", ty="i32")
            record = e.node("record_type", name="Details", fields=[old_field,arg_field,observed])
            param, = e.parameters(["n"])
            amount = e.node("let", name="seen", ty="i32", value=e.read(param))
            scoped = e.node("let", name="temporary", ty="i32", value=e.integer(8))
            branch = e.node("if", condition=e.node("bool", value=True),
                            then_block=e.node("block", statements=[scoped]), else_block=e.node("block", statements=[]))
            block = e.node("block", statements=[branch,amount])
            result = e.binary("add", e.read(amount), e.integer(1))
            legacy = e.node("function", name="legacy_api", params=[param], body=block, result=result, returns="i32")
            called = e.node("call", function=legacy, args=[e.integer(10)])
            consumer = e.function("consumer", [], called)
            c_export = e.node("c_export", function=legacy, symbol="legacy_api", arity=1)
            e.node("module", name="api", functions=[legacy,consumer], exports=[legacy,consumer])
            example = e.node("requirement", statement="Keep the old caller result", targets=[consumer],
                             expected_result=11, retained=True)
            e.commit(self.binary, graph)
            before = graph.read_bytes()
            graph.with_name("base.spg.json").write_bytes(before)
            edit = dict(op="expose_return_details",function={"module":"api","name":"legacy_api"},
                        variant="with_details",record=record,legacy_field=old_field,retain_delegation="Keep the old result",
                        bindings=[dict(field=arg_field,binding=param),dict(field=observed,binding=amount)])
            wrong_scope = {**edit, "bindings":[edit["bindings"][0],dict(field=observed,binding=scoped)]}
            reply, failure = call(self.binary, graph, "apply", dict(revision=1,verify=True,edits=[wrong_scope]))
            self.assertTrue(reply["isError"], failure)
            self.assertEqual(failure["diagnostics"][0]["code"],"invalid_result_binding")
            self.assertEqual(graph.read_bytes(),before)

            reply, receipt = call(self.binary, graph, "apply", dict(revision=1,verify=True,edits=[edit]))
            self.assertFalse(reply["isError"], receipt)
            self.assertEqual(receipt["verified_requirements"],[example])
            refactoring, = receipt["refactorings"]
            detailed = refactoring["detailed"]
            self.assertEqual((refactoring["legacy"],refactoring["legacy_field"]),(legacy,old_field))
            after = graph.read_bytes()
            old_nodes, nodes = json.loads(before)["nodes"], json.loads(after)["nodes"]
            self.assertEqual(nodes[str(called)],old_nodes[str(called)])
            self.assertEqual(nodes[str(c_export)],old_nodes[str(c_export)])
            self.assertEqual(nodes[str(legacy)]["params"],[param])
            self.assertEqual(nodes[str(detailed)]["body"],block)
            self.assertEqual(nodes[str(nodes[str(detailed)]["result"])]["fields"][0],dict(field=old_field,value=result))

            wrapper = nodes[str(legacy)]["result"]
            retarget = dict(op="replace",id=wrapper,node={**nodes[str(wrapper)],"field":observed})
            reply, refused = call(self.binary, graph, "apply", dict(revision=2,edits=[retarget]))
            self.assertTrue(reply["isError"], refused)
            self.assertEqual(refused["diagnostics"][0]["code"],"delegation_mismatch")
            self.assertEqual(graph.read_bytes(),after)

            case = dict(kind="requirement",statement="Expose input and observation",targets=[detailed],inputs=[10],
                        expected_result={"record":record,"fields":{str(old_field):11,str(arg_field):10,str(observed):10}})
            reply, accepted = call(self.binary, graph, "apply", dict(revision=2,verify=True,
                                    edits=[dict(op="insert",node=case)]))
            self.assertFalse(reply["isError"], accepted)
            self.assertEqual(len(accepted["verified_requirements"]),2)

    def test_observe_details_uses_committed_examples_and_rejects_changed_source(self):
        with TemporaryDirectory() as tmp:
            graph = Path(tmp) / "observations.spg.json"
            edits = GraphEdits()
            old_field = edits.node("record_field", name="legacy", ty="i32")
            field = edits.node("record_field", name="detail", ty="i32")
            record = edits.node("record_type", name="Details", fields=[old_field, field])
            param, = edits.parameters(["argument"])
            constant = edits.integer(5)
            reported = edits.node("let", name="reported", ty="i32",
                                  value=edits.binary("add", edits.read(param), constant))
            legacy = edits.node("function", name="legacy", params=[param], returns="i32",
                                body=edits.node("block",statements=[reported]), result=edits.read(param))
            edits.node("module", name="api", functions=[legacy], exports=[legacy])
            kept = dict(kind="requirement",statement="The scalar returns the input",targets=[legacy],
                        inputs=[12],expected_result=12,retained=True)
            first = edits.node(**kept)
            duplicate = edits.node(**dict(kept,statement="An additional matching condition"))
            edits.commit(self.binary, graph)
            before = graph.read_bytes()
            swap = dict(op="expose_return_details",function=legacy,variant="details",record=record,
                        legacy_field=old_field,bindings=[dict(field=field,binding=reported)],
                        observe_retained_examples=True)

            replacement = dict(op="replace",id=constant,node=dict(kind="i32",value=6))
            reply, failure = call(self.binary, graph, "apply",
                                  dict(revision=1,verify=True,edits=[replacement, swap]))
            self.assertTrue(reply["isError"], failure)
            self.assertEqual(failure["diagnostics"][0]["code"],"changed_observation_source")
            self.assertEqual(graph.read_bytes(),before)

            bad_source = graph.with_name("bad-source.spg.json")
            damaged = json.loads(before)
            damaged["nodes"][str(first)]["expected_result"] = 13
            bad_snapshot = json.dumps(damaged).encode()
            bad_source.write_bytes(bad_snapshot)
            reply, failure = call(self.binary, bad_source, "apply",dict(revision=1,edits=[swap]))
            self.assertTrue(reply["isError"], failure)
            self.assertEqual(failure["diagnostics"][0]["code"],"observation_source_mismatch")
            self.assertEqual(failure["diagnostics"][0]["node"],first)
            self.assertEqual(bad_source.read_bytes(),bad_snapshot)

            new_draft_case = dict(op="insert",node=dict(kept,inputs=[99],expected_result=99))
            reply, receipt = call(self.binary, graph, "apply",
                                  dict(revision=1,verify=True,edits=[new_draft_case,swap]))
            self.assertFalse(reply["isError"], receipt)
            proof, = receipt["refactorings"]
            self.assertEqual(proof["examples"],dict(source_revision=1,observed_examples=2,retained_examples=1))
            nodes = json.loads(graph.read_bytes())["nodes"]
            generated, = [node for node in nodes.values() if node.get("targets") == [proof["detailed"]]]
            self.assertEqual(generated["inputs"],[12])
            self.assertTrue(generated["retained"])
            self.assertEqual(generated["expected_result"],{
                "record": record, "fields": {str(old_field):12,str(field):17},
            })
            self.assertIn(first,receipt["verified_requirements"])
            self.assertIn(duplicate,receipt["verified_requirements"])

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
                (status, {**nodes[str(status)],"ty":{"record":record}}, "cyclic_record_type"),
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

    def test_native_record_projection_and_output_come_from_one_invocation(self):
        with TemporaryDirectory() as tmp:
            graph = Path(tmp) / "records.spg.json"
            e = GraphEdits()
            status = e.node("record_field", name="status", ty="i32")
            consumed = e.node("record_field", name="consumed", ty="size")
            written = e.node("record_field", name="written", ty="size")
            record = e.node("record_type", name="Details", fields=[status, consumed, written])
            output = e.node("parameter", name="output", ty="byte_output")
            byte = e.integer(65)
            write = e.node("view_write_byte", view=e.read(output), value=byte, index=e.node("size", value=0))
            stage = e.node("let", name="wrote", ty="bool", value=write)
            count = e.node("size", value=4)
            result = e.node("record_value", record=record, fields=[
                {"field":status,"value":e.integer(0)}, {"field":consumed,"value":count},
                {"field":written,"value":e.node("size",value=1)},
            ])
            api = e.node("function", name="report", params=[output], returns={"record":record},
                         result=result, body=e.node("block",statements=[stage]))
            legacy_output = e.node("parameter", name="output", ty="byte_output")
            legacy = e.node("function", name="old_count", params=[legacy_output], returns="size",
                           body=e.node("block",statements=[]),
                           result=e.node("record_get", field=written,
                                         value=e.node("call",function=api,args=[e.read(legacy_output)])))
            e.node("module", name="api", functions=[api,legacy], exports=[api,legacy])
            inputs = [{"output":{"initial":[0,7],"expected":[65,7]}}]
            full = {"record":record,"fields":{str(status):0,str(consumed):{"size":4},str(written):{"size":1}}}
            partial = {"record":record,"fields":{str(written):{"size":1}}}
            requirement = e.node("requirement", statement="Keep the full result", targets=[api],
                                 expected_result=full, inputs=inputs, retained=True)
            e.node("requirement", statement="Keep the written count", targets=[api],
                   expected_result=partial, inputs=inputs, retained=True)
            e.node("requirement", statement="Keep the legacy result", targets=[legacy],
                   expected_result={"size":1}, inputs=inputs, retained=True)
            e.commit(self.binary, graph)
            original = graph.read_bytes()
            graph.with_name("base.spg.json").write_bytes(original)
            reply, verified = call(self.binary, graph, "verify", {})
            self.assertFalse(reply["isError"], verified)
            checks = verified["function_checks"]
            self.assertEqual([row["actual"] for row in checks], [full, partial, {"size":1}])
            self.assertTrue(all(row["passed"] for row in checks))
            self.assertEqual(checks[0]["outputs"], [{"argument":0,"bytes":2}])
            reply, links = call(self.binary, graph, "nodes", {"incoming_to":consumed})
            self.assertFalse(reply["isError"], links)
            self.assertIn({"id":requirement,"kind":"requirement"}, links["incoming"]["sources"])
            self.assertIn({"id":result,"kind":"field"}, links["incoming"]["sources"])

            snapshot = json.loads(original)
            nodes = snapshot["nodes"]
            extra = snapshot["next_id"]
            reply, extended = call(self.binary, graph, "apply", {"revision":1,"verify":True,"edits":[
                {"op":"insert","node":{"kind":"record_field","name":"completely_read","ty":"bool"}},
                {"op":"insert","node":{"kind":"bool","value":True}},
                {"op":"replace","id":record,"node":{**nodes[str(record)],"fields":[status, consumed, written, extra]}},
                {"op":"replace","id":result,"node":{**nodes[str(result)],"fields":[
                    *nodes[str(result)]["fields"], {"field":extra,"value":extra+1},
                ]}},
            ]})
            self.assertFalse(reply["isError"], extended)
            self.assertEqual(len(extended["verified_requirements"]), 3)
            committed = graph.read_bytes()

            mutation = {"op":"replace","id":count,"node":{"kind":"size","value":7}}
            reply, refused = call(self.binary, graph, "apply", {"revision":2,"verify":True,"edits":[mutation]})
            self.assertTrue(reply["isError"], refused)
            diagnostic, = refused["diagnostics"]
            self.assertEqual(diagnostic["node"], requirement)
            self.assertEqual(diagnostic["function_result"]["actual"]["fields"][str(consumed)], {"size":7})
            self.assertEqual(graph.read_bytes(), committed)

            reply, changed = call(self.binary, graph, "apply", {"revision":2,"edits":[mutation]})
            self.assertFalse(reply["isError"], changed)
            reply, review = call(self.binary, graph, "review", {"base":"base.spg.json","section":"prior_summary",
                                 "example_scope":"affected","compare_baseline":True})
            self.assertFalse(reply["isError"], review)
            self.assertEqual(review["baseline_comparison"]["regression"], 1)
            self.assertEqual(review["baseline_comparison"]["passes_in_both"], 2)
            self.assertEqual(review["items"][0]["id"], requirement)

    def test_delegate_copies_only_retained_unsubstituted_field_observations(self):
        with TemporaryDirectory() as tmp:
            graph = Path(tmp) / "projection.spg.json"
            e = GraphEdits()
            selected = e.node("record_field", name="count", ty="i32")
            marker = e.node("record_field", name="marker", ty="i32")
            record = e.node("record_type", name="Observation", fields=[selected, marker])
            count = e.function("count", [], e.integer(3))
            replacement = e.function("alternate_count", [], e.integer(7))

            def output():
                return e.node("parameter", name="out", ty="byte_output")

            destination = output()
            write = e.node("view_write_byte", view=e.read(destination),
                           index=e.node("size", value=0), value=e.integer(65))
            result = e.node("record_value", record=record, fields=[
                {"field":selected, "value":e.node("call", function=count, args=[])},
                {"field":marker, "value":e.integer(9)},
            ])
            source = e.node("function", name="details", params=[destination], returns={"record":record}, result=result,
                            body=e.node("block", statements=[e.node("let", name="wrote", ty="bool", value=write)]))
            direct = e.function("direct_count", [output()], e.node("hole", ty="i32"))
            wrapper = e.function("native_count", [output()], e.node("hole", ty="i32"))
            boundary = e.node("c_export", function=wrapper, symbol="native_count",
                              signature={"params":["mutable_u8_bytes"], "returns":"i32"})
            exports = [source, direct, wrapper]
            e.node("module", name="api", functions=[count, replacement, *exports], exports=[count, *exports])
            rule = e.node("requirement", statement="Expose the count through both entry points",
                          targets=[direct,boundary], retained=True, delegation={"function":source,"field":selected})

            def inputs(initial):
                return [{"output":{"initial":[initial,42],"expected":[65,42]}}]

            def observe(initial, fields, retained=True, **extra):
                return e.node("requirement", statement="Observe a record", targets=[source], inputs=inputs(initial),
                              retained=retained, expected_result={"record":record,"fields":fields}, **extra)

            observe(0, {str(selected):3,str(marker):9})
            observe(0, {str(selected):3})
            observe(1, {str(selected):3})
            observe(2, {str(marker):9})
            observe(3, {str(selected):3}, retained=False)
            observe(4, {str(selected):7}, substitute={"function":count, "replacement":replacement})
            e.node("requirement", statement="Existing native observation", targets=[boundary],
                   retained=True, inputs=inputs(0), expected_result=3)
            e.commit(self.binary, graph)

            edit = {"op":"implement_delegation","requirement":rule,"inherit_examples":True}
            reply, applied = call(self.binary, graph, "apply", {"revision":1,"edits":[edit],"verify":True})
            self.assertFalse(reply["isError"], applied)
            self.assertEqual(applied["refactorings"], [
                {"edit":0,"requirement":rule,"implemented_wrappers":2,"inherited_examples":3},
            ])
            nodes = json.loads(graph.read_bytes())["nodes"]
            checks = [(int(i), n) for i,n in nodes.items() if n.get("statement", "").startswith("Check field ")]
            observed = {(n["targets"][0], n["inputs"][0]["output"]["initial"][0]) for _, n in checks}
            self.assertEqual(observed, {(direct,0),(direct,1),(boundary,1)})
            for identifier, node in checks:
                self.assertIn(identifier, applied["verified_requirements"])
                self.assertTrue(node["retained"])
                self.assertEqual(node["expected_result"], 3)
                self.assertEqual(node["inputs"][0]["output"]["expected"], [65,42])

            reply, replay = call(self.binary, graph, "apply", {"revision":2,"edits":[edit]})
            self.assertFalse(reply["isError"], replay)
            self.assertEqual(replay["refactorings"], [
                {"edit":0,"requirement":rule,"implemented_wrappers":0,"inherited_examples":0},
            ])
