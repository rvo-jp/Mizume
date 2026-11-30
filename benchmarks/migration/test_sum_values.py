"""Check typed alternatives through editing, native observations and module updates."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import GraphEdits, call, regression_binary


class SumValueTests(unittest.TestCase):
    binary = regression_binary()

    def test_round_trips_only_the_payload_of_the_selected_variant(self):
        with TemporaryDirectory() as tmp:
            graph = Path(tmp) / "values.spg.json"
            e = GraphEdits()
            reason = e.node("record_field", name="at", ty="size")
            retry = e.node("record_field", name="can_retry", ty="bool")
            detail = e.node("record_type", name="Error", fields=[reason, retry])
            parsed = e.node("sum_variant", name="parsed", payload="size")
            rejected = e.node("sum_variant", name="rejected", payload={"record": detail})
            empty = e.node("sum_variant", name="empty")
            variants = [parsed, rejected, empty]
            outcome = e.node("sum_type", name="Result", variants=variants)
            result_type = {"sum": outcome}

            def make(variant, **fields):
                return e.node("sum_value", sum=outcome, variant=variant, **fields)

            source = e.node("parameter", name="input", ty=result_type)
            number = e.node("parameter", name="number", ty="size")
            error = e.node("parameter", name="error", ty={"record": detail})

            inner = e.node("match_sum", sum=outcome, value=make(empty), returns=result_type, arms=[
                dict(variant=parsed, result=make(empty)),
                dict(variant=rejected, result=make(empty)),
                dict(variant=empty, result=make(parsed, payload=e.read(number))),
            ])
            arms = [dict(variant=parsed, binding=number, result=inner),
                    dict(variant=rejected, binding=error, result=make(rejected, payload=e.read(error))),
                    dict(variant=empty, result=make(empty))]
            branching = dict(kind="match_sum", sum=outcome, value=e.read(source), returns=result_type,
                             arms=arms)
            selected = e.node(**branching)
            fn = e.node("function", name="copy", params=[source], returns=result_type,
                        body=e.node("block", statements=[]), result=selected)
            e.node("module", name="values", functions=[fn], exports=[fn])

            def literal(variant, **fields):
                return dict(sum=outcome, variant=variant, **fields)

            size = dict(size=str(2**64 - 1))
            invalid = literal(rejected, payload=dict(record=detail, fields={str(reason): size, str(retry): True}))
            projection = literal(rejected, payload=dict(record=detail, fields={str(reason): size}))
            cases = [(literal(parsed, payload=size), literal(parsed, payload=size)),
                     (invalid, projection), (literal(empty), literal(empty))]
            for value, expected in cases:
                e.node("requirement", statement="Observe the selected alternative and its payload",
                       targets=[fn], retained=True, inputs=[value], expected_result=expected)
            e.commit(self.binary, graph)
            reply, evidence = call(self.binary, graph, "verify", dict(strict=True))
            self.assertFalse(reply["isError"], evidence)
            self.assertCountEqual([row["actual"] for row in evidence["function_checks"]],
                                  [expected for _, expected in cases])

            before = graph.read_bytes()
            malformed = [literal(parsed), literal(empty, payload=size), literal(rejected, payload=size)]
            for value in malformed:
                reply, rejected_fixture = call(self.binary, graph, "apply", dict(revision=1, verify=True, edits=[
                    dict(op="insert", node=dict(kind="requirement", statement="Reject an impossible observation",
                         targets=[fn], retained=True, inputs=[literal(empty)], expected_result=value))]))
                self.assertTrue(reply["isError"], rejected_fixture)
                self.assertEqual(rejected_fixture["diagnostics"][0]["code"], "invalid_function_example")
                self.assertEqual(graph.read_bytes(), before)

            # Omission must also remove the arm's contained nodes to test coverage itself.
            removed = arms[2]["result"]
            incomplete = [dict(op="replace", id=selected, node=branching | {"arms": arms[:2]}),
                          dict(op="remove", id=removed)]
            reply, evidence = call(self.binary, graph, "apply", dict(revision=1, edits=incomplete))
            self.assertTrue(reply["isError"], evidence)
            self.assertEqual(evidence["diagnostics"][0]["code"], "nonexhaustive_sum_match")
            self.assertEqual(graph.read_bytes(), before)

            wrong_payload = dict(op="insert", node=dict(kind="size", value=0))
            change = dict(op="replace", id=removed,
                          node=dict(kind="sum_value", sum=outcome, variant=empty, payload=e.next_id))
            reply, evidence = call(self.binary, graph, "apply", dict(revision=1, edits=[wrong_payload, change]))
            self.assertTrue(reply["isError"], evidence)
            self.assertEqual(evidence["diagnostics"][0]["code"], "invalid_sum_value")
            self.assertEqual(graph.read_bytes(), before)

    def test_preserves_missing_and_present_zero_in_records_and_nested_results(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            old, revision, client = [root / (name + ".spg.json") for name in ("source", "revision", "client")]
            e = GraphEdits()
            missing = e.node("sum_variant", name="missing")
            present = e.node("sum_variant", name="present", payload="size")
            time = e.node("sum_type", name="OptionalTime", variants=[missing, present])
            departure = e.node("record_field", name="departure", ty={"sum": time})
            row = e.node("record_type", name="Stop", fields=[departure])
            payload = e.node("sum_variant", name="record", payload={"record": row})
            envelope = e.node("sum_type", name="Observation", variants=[payload])
            row_type = {"record": row}
            value = e.node("parameter", name="row", ty=row_type)
            identity = e.node("function", name="copy", params=[value], returns=row_type,
                              body=e.node("block", statements=[]), result=e.read(value))
            value = e.node("parameter", name="row", ty=row_type)
            wrap = e.node("function", name="observe", params=[value], returns={"sum": envelope},
                          body=e.node("block", statements=[]),
                          result=e.node("sum_value", sum=envelope, variant=payload, payload=e.read(value)))
            e.node("module", name="schedule", functions=[identity, wrap], exports=[identity, wrap])
            wanted = []
            for variant, seconds in ((missing, {}), (present, {"payload": {"size": 0}})):
                sample = {"record": row, "fields": {str(departure): {"sum": time, "variant": variant, **seconds}}}
                wrapped = {"sum": envelope, "variant": payload, "payload": sample}
                for function, result in ((identity, sample), (wrap, wrapped)):
                    wanted.append(result)
                    e.node("requirement", statement="Preserve the selected alternative in the row",
                           targets=[function], retained=True, inputs=[sample], expected_result=result)
            e.commit(self.binary, old)
            reply, evidence = call(self.binary, old, "verify", {"strict": True})
            self.assertFalse(reply["isError"], evidence)
            self.assertCountEqual([item["actual"] for item in evidence["function_checks"]], wanted)

            # Changing the alternatives changes the public record even though the record ID stays.
            revision.write_bytes(old.read_bytes())
            reply, result = call(self.binary, revision, "apply", {"revision": 1, "edits": [
                {"op": "insert", "node": {"kind": "sum_variant", "name": "estimated"}},
                {"op": "replace", "id": time, "node": {
                    "kind": "sum_type", "name": "OptionalTime", "variants": [missing, present, e.next_id],
                }},
            ]})
            self.assertFalse(reply["isError"], result)

            def pin(file):
                return {"snapshot": file.name, "sha256": sha256(file.read_bytes()).hexdigest()}

            reply, result = call(self.binary, client, "apply", {"revision": 0, "edits": [
                {"op": "import_module", "module": "schedule", **pin(old)},
            ]})
            self.assertFalse(reply["isError"], result)
            stable = client.read_bytes()
            reply, result = call(self.binary, client, "apply", {"revision": 1, "edits": [
                {"op": "update_module", "module": "schedule", "from": pin(old), "to": pin(revision)},
            ]})
            self.assertTrue(reply["isError"], result)
            self.assertEqual(result["diagnostics"][0]["code"], "module_api_changed")
            self.assertEqual(client.read_bytes(), stable)

    def test_refuses_a_value_cycle_through_a_sum_payload(self):
        with TemporaryDirectory() as tmp:
            graph = Path(tmp) / "cycle.spg.json"
            e = GraphEdits()
            variant = e.node("sum_variant", name="nested", payload={"record": 4})
            child = e.node("sum_type", name="Child", variants=[variant])
            field = e.node("record_field", name="child", ty={"sum": child})
            self.assertEqual(e.node("record_type", name="Parent", fields=[field]), 4)
            reply, result = call(self.binary, graph, "apply", {"revision": 0, "edits": e.requests[1:]})
            self.assertTrue(reply["isError"], result)
            self.assertEqual(result["diagnostics"][0]["code"], "cyclic_record_type")
            self.assertFalse(graph.exists())

    def test_agent_scaffolds_the_exhaustive_match_and_fills_each_typed_hole(self):
        with TemporaryDirectory() as tmp:
            graph = Path(tmp) / "scaffold.spg.json"
            e = GraphEdits()
            parsed = e.node("sum_variant",name="parsed",payload="size")
            empty = e.node("sum_variant",name="empty")
            overflow = e.node("sum_variant",name="overflow")
            sum_id = e.node("sum_type",name="Parsed",variants=[parsed,empty,overflow])
            sum_type = dict(sum=sum_id)
            value = e.node("parameter",name="parsed",ty=sum_type)
            foreign = e.node("parameter",name="other",ty=sum_type)
            outside = e.function("other",[foreign],e.integer(0))
            hole = e.node("hole",ty="size")
            fn = e.node("function",name="classify",params=[value],returns="size",
                        body=e.node("block",statements=[]),result=hole)
            e.node("module",name="consumer",functions=[outside,fn],exports=[fn])
            for variant, payload, wanted in ((parsed,127,127),(empty,None,0),(overflow,None,1)):
                observed = dict(sum=sum_id,variant=variant)
                if payload is not None:
                    observed["payload"] = dict(size=payload)
                e.node("requirement",statement="The selected variant controls its result",
                       targets=[fn],retained=True,inputs=[observed],expected_result=dict(size=wanted))
            e.commit(self.binary,graph)
            baseline=graph.read_bytes()

            edit=dict(op="scaffold_sum_match",hole=hole,binding=value)
            for changes in (dict(edits=[edit | {"binding":foreign}]),
                            dict(edits=[edit],verify=True)):
                reply, failed = call(self.binary,graph,"apply",dict(revision=1,**changes))
                self.assertTrue(reply["isError"],failed)
                self.assertEqual(graph.read_bytes(),baseline)

            reply, staged = call(self.binary,graph,"apply",dict(revision=1,edits=[edit]))
            self.assertFalse(reply["isError"],staged)
            new = staged["refactorings"][0]
            read, slot, first, second, third = range(e.next_id,e.next_id+5)
            arms = [dict(variant=parsed,binding=slot,result=first),
                    dict(variant=empty,result=second),dict(variant=overflow,result=third)]
            self.assertEqual(new,dict(edit=0,node=hole,sum=sum_id,arms=arms))

            explicit = [
                dict(op="insert",node=dict(kind="read",binding=value)),
                dict(op="insert",node=dict(kind="parameter",name="payload",ty="size")),
                *[dict(op="insert",node=dict(kind="hole",ty="size")) for _ in range(3)],
                dict(op="replace",id=hole,node=dict(kind="match_sum",sum=sum_id,value=read,returns="size",arms=arms)),
            ]
            control = graph.with_name("manual.spg.json")
            control.write_bytes(baseline)
            reply, staged = call(self.binary,control,"apply",dict(revision=1,edits=explicit))
            self.assertFalse(reply["isError"],staged)
            self.assertEqual(json.loads(graph.read_bytes())["nodes"],
                             json.loads(control.read_bytes())["nodes"])

            replacements = [dict(kind="read",binding=slot),dict(kind="size",value=0),dict(kind="size",value=1)]
            reply, checked = call(self.binary,graph,"apply",dict(revision=2,verify=True,edits=[
                dict(op="replace",id=arm["result"],node=node) for arm,node in zip(arms,replacements,strict=True)]))
            self.assertFalse(reply["isError"],checked)
            self.assertEqual(len(checked["verified_requirements"]),3)

    def test_one_explicit_reuse_extends_two_hundred_matches_without_copying_bodies(self):
        with TemporaryDirectory() as directory:
            graph = Path(directory) / "large.spg.json"
            control = graph.with_name("manual.spg.json")
            e = GraphEdits()
            some = e.node("sum_variant",name="present",payload="size")
            skipped = e.node("sum_variant",name="skipped",payload="size")
            kind = e.node("sum_type",name="Outcome",variants=[some,skipped])
            ty = {"sum":kind}
            matches = []
            functions = []
            for i in range(200):
                source = e.node("parameter",name="input",ty=ty)
                value = e.node("parameter",name="payload",ty="size")
                branches = [dict(variant=some,result=e.node("size",value=i)),
                            dict(variant=skipped,binding=value,
                                 result=e.binary("size_add",e.read(value),e.node("size",value=i)))]
                projection = e.node("match_sum",sum=kind,value=e.read(source),returns="size",arms=branches)
                function = e.node("function",name=f"f_{i}",params=[source],returns="size",
                                  body=e.node("block",statements=[]),result=projection)
                matches.append(projection)
                functions.append(function)
                e.node("requirement",statement="Keep the original payload branch",
                       targets=[function],inputs=[dict(sum=kind,variant=skipped,payload=dict(size=53))],
                       expected_result=dict(size=i+53),retained=True)
            e.node("module",name="consumers",functions=functions,exports=functions)
            e.commit(self.binary,graph)
            baseline = graph.read_bytes()
            control.write_bytes(baseline)
            fresh = e.next_id
            edit = dict(op="extend_sum",sum=kind,name="deferred",payload="size",reuse=skipped)

            incompatible = edit | {"payload":"i32"}
            reply, denied = call(self.binary,graph,"apply",dict(revision=1,edits=[incompatible]))
            self.assertTrue(reply["isError"],denied)
            self.assertEqual(denied["diagnostics"][0]["code"],"incompatible_sum_variant")
            self.assertEqual(graph.read_bytes(),baseline)

            reply, updated = call(self.binary,graph,"apply",dict(revision=1,verify=True,edits=[edit]))
            self.assertFalse(reply["isError"],updated)
            self.assertEqual(updated["refactorings"][0],dict(edit=0,sum=kind,variant=fresh,
                             updated_matches=200,created_holes=0))
            self.assertEqual(len(updated["verified_requirements"]),200)
            before_nodes = json.loads(baseline)["nodes"]
            manual = [
                dict(op="insert",node=dict(kind="sum_variant",name="deferred",payload="size")),
                dict(op="replace",id=kind,node=before_nodes[str(kind)] | {"variants":[some,skipped,fresh]}),
            ]
            for node in matches:
                match = before_nodes[str(node)]
                manual.append(dict(op="replace",id=node,node=match | {"arms":[match["arms"][0],
                                  match["arms"][1] | {"alternatives":[fresh]}]}))
            reply, completed = call(self.binary,control,"apply",dict(revision=1,verify=True,edits=manual))
            self.assertFalse(reply["isError"],completed)
            self.assertEqual(len(completed["verified_requirements"]),200)
            self.assertEqual(json.loads(graph.read_bytes())["nodes"], json.loads(control.read_bytes())["nodes"])

            probes = [
                dict(op="insert",node=dict(kind="requirement",statement="Observe the new grouped payload",
                     targets=[functions[i]],inputs=[dict(sum=kind,variant=fresh,payload=dict(size=197))],
                     expected_result=dict(size=197+i),retained=True)) for i in (0,1,99,199)
            ]
            reply, verified = call(self.binary,graph,"apply",dict(revision=2,verify=True,edits=probes))
            self.assertFalse(reply["isError"],verified)
            self.assertEqual(len(verified["verified_requirements"]),204)

    def test_extending_without_reuse_preserves_the_unresolved_decision(self):
        with TemporaryDirectory() as directory:
            graph = Path(directory) / "unresolved.spg.json"
            e = GraphEdits()
            old = e.node("sum_variant",name="known")
            sum_id = e.node("sum_type",name="Result",variants=[old])
            value = e.node("parameter",name="input",ty={"sum":sum_id})
            selected = e.node("match_sum",sum=sum_id,value=e.read(value),returns="i32",
                              arms=[dict(variant=old,result=e.integer(1))])
            function = e.node("function",name="unwrap",params=[value],returns="i32",
                              body=e.node("block",statements=[]),result=selected)
            e.node("module",name="values",functions=[function],exports=[function])
            e.node("requirement",statement="Keep the original explicit branch",targets=[function],
                   inputs=[dict(sum=sum_id,variant=old)],expected_result=1,retained=True)
            e.commit(self.binary,graph)
            prior = graph.read_bytes()
            edit = dict(op="extend_sum",sum=sum_id,name="new",payload="size")
            reply, rejected = call(self.binary,graph,"apply",dict(revision=1,verify=True,edits=[edit]))
            self.assertTrue(reply["isError"],rejected)
            self.assertEqual(graph.read_bytes(),prior)

            reply, staged = call(self.binary,graph,"apply",dict(revision=1,edits=[edit]))
            self.assertFalse(reply["isError"],staged)
            self.assertEqual(staged["refactorings"][0]["created_holes"],1)
            nodes = json.loads(graph.read_bytes())["nodes"]
            arm = nodes[str(selected)]["arms"][1]
            self.assertEqual(nodes[str(arm["binding"])]["ty"],"size")
            self.assertEqual(nodes[str(arm["result"])],dict(kind="hole",ty="i32"))
            reply, verified = call(self.binary,graph,"apply",dict(revision=2,verify=True,edits=[
                dict(op="replace",id=arm["result"],node=dict(kind="i32",value=5))]))
            self.assertFalse(reply["isError"],verified)
            self.assertEqual(len(verified["verified_requirements"]),1)

    def test_expanded_layout_bound_counts_variant_payloads(self):
        with TemporaryDirectory() as tmp:
            graph = Path(tmp) / "bound.spg.json"
            e = GraphEdits()
            record = e.node("record_type", name="Leaf", fields=[])
            for layer in range(10):
                fields = [e.node("record_field", name=f"branch_{i}", ty={"record":record})
                          for i in range(2)]
                record = e.node("record_type", name=f"Layer_{layer}", fields=fields)
            variants = [e.node("sum_variant", name=f"case_{i}", payload={"record":record}) for i in range(3)]
            e.node("sum_type", name="TooLarge", variants=variants)
            reply, rejected = call(self.binary, graph, "apply", dict(revision=0, edits=e.requests[1:]))
            self.assertTrue(reply["isError"], rejected)
            self.assertEqual(rejected["diagnostics"][0]["code"], "sum_layout_limit")
            self.assertFalse(graph.exists())

    def test_module_update_protects_an_exhaustive_public_sum(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            old, new, client = [root / (name + ".spg.json") for name in ("old", "new", "client")]
            e = GraphEdits()
            first = e.node("sum_variant", name="before")
            second = e.node("sum_variant", name="after")
            result = e.node("sum_type", name="Outcome", variants=[first, second])
            source = e.node("parameter", name="value", ty={"sum": result})
            fn = e.node("function", name="pass", params=[source], returns={"sum": result},
                        body=e.node("block", statements=[]), result=e.read(source))
            e.node("module", name="contract", functions=[fn], exports=[fn])
            e.commit(self.binary, old)
            new.write_bytes(old.read_bytes())
            edits = [dict(op="insert", node=dict(kind="sum_variant", name="unknown")),
                     dict(op="replace", id=result, node=dict(kind="sum_type", name="Outcome",
                                                            variants=[first, second, e.next_id]))]
            reply, revised = call(self.binary, new, "apply", dict(revision=1, edits=edits))
            self.assertFalse(reply["isError"], revised)

            def pin(file):
                return dict(snapshot=file.name, sha256=sha256(file.read_bytes()).hexdigest())

            reply, built = call(self.binary, client, "apply", dict(revision=0, edits=[
                dict(op="import_module", module="contract", **pin(old))]))
            self.assertFalse(reply["isError"], built)
            before = client.read_bytes()
            reply, refused = call(self.binary, client, "apply", dict(revision=1, edits=[
                dict(op="update_module", module="contract", **{"from": pin(old), "to": pin(new)})]))
            self.assertTrue(reply["isError"], refused)
            self.assertEqual(refused["diagnostics"][0]["code"], "module_api_changed")
            self.assertEqual(client.read_bytes(), before)
