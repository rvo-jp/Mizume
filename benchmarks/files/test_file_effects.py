"""Test reachable file operations, retained policies, and incomplete SPG slices through MCP."""
import json
import tempfile
from pathlib import Path
import unittest

from benchmarks.support import GraphEdits, call, regression_binary


class FileEffectTests(unittest.TestCase):
    binary = regression_binary()

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.graph = Path(work.name)/"effects.spg.json"

    def tool(self, name, **args):
        response, body = call(self.binary, self.graph, name, args)
        return response["isError"], body

    def success(self, name, **args):
        failed, body = self.tool(name, **args)
        self.assertFalse(failed, body)
        return body

    def test_chooses_a_local_file_delegate_from_an_effect_policy_and_outputs(self):
        e = GraphEdits()

        def options():
            return [e.node("parameter", name=name, ty=ty)
                    for name, ty in (("source", "path"), ("target", "path"), ("check_only", "bool"))]

        def variant(name, *, copy, rewrite_source=False, always=False):
            src, dst, checking = options()
            from_file = dict(source=e.read(src)) if copy else {}
            data = e.node("byte_buffer", name="result", **from_file)
            writes = [e.node("save_bytes", buffer=data, path=e.read(dst))]
            if rewrite_source:
                writes.insert(0, e.node("save_bytes", buffer=data, path=e.read(src)))
            steps = [data, *writes]
            if not always:
                steps = [e.node("if", condition=e.read(checking),
                                then_block=e.node("block", statements=[]),
                                else_block=e.node("block", statements=steps))]
            return e.node("function", name=name, params=[src, dst, checking], returns="i32",
                          body=e.node("block", statements=steps), result=e.integer(0))

        extra_write = variant("rewrite_input_and_copy", copy=True, rewrite_source=True)
        wrong = variant("write_empty", copy=False)
        wanted = variant("copy_file", copy=True)
        writes_during_check = variant("copy_even_for_check", copy=True, always=True)
        candidates = [extra_write, writes_during_check, wrong, wanted]
        library = e.node("module", name="library", functions=candidates, exports=candidates)
        target_arguments = options()
        selected = e.function("write_report", target_arguments, e.node("hole", ty="i32"))
        src, dst, checking = options()
        redirect = e.node("call", function=selected, args=[e.read(src), e.read(dst), e.read(checking)])
        entry = e.function("publish", [src, dst, checking], redirect)
        e.node("module", name="app", functions=[selected, entry], exports=[entry])
        e.requests.append(dict(op="set_entry", entry=entry))
        policy = e.node("requirement", statement="Never write through the source path",
                        targets=[entry], retained=True, allowed_file_effects=[
                            dict(effect="read", parameter=src), dict(effect="write", parameter=dst)
                        ], file_read_limits=[dict(parameter=src, max_bytes=8)])
        guard = e.node("requirement", statement="Check-only mode performs no file operations",
                       targets=[entry], retained=True, allowed_file_effects=dict(
                           when=dict(parameter=checking, equals=True), allow=[]))
        fixture = e.node("requirement", statement="Conserve the expected data",
                         targets=[entry], retained=True, exit_code=0, inputs=["input", "output", False],
                         files=dict(setup={"input": "ABC"}, expect={"input": "ABC", "output": "ABC"}))
        e.commit(self.binary, self.graph)

        choose = dict(op="complete_call", function=selected, library=library)
        separate = self.graph.with_name("output-check-only.spg.json")
        separate.write_bytes(self.graph.read_bytes())
        reply, unprotected = call(self.binary, separate, "apply", dict(revision=1, edits=[
            dict(op="set_requirement_retained", id=policy, retained=False),
            dict(op="remove", id=policy),
        ]))
        self.assertFalse(reply["isError"], unprotected)
        reply, refusal = call(self.binary, separate, "apply", dict(revision=2, edits=[choose]))
        self.assertTrue(reply["isError"], refusal)
        self.assertEqual(refusal["diagnostics"][0]["code"], "missing_synthesis_examples")
        snapshot = json.loads(separate.read_bytes())
        manual = GraphEdits(2, snapshot["next_id"])
        hole = snapshot["nodes"][str(selected)]["result"]
        manual.requests.append(dict(op="replace", id=hole, node=dict(kind="call", function=extra_write,
                                    args=[manual.read(arg) for arg in target_arguments])))
        reply, observed = call(self.binary, separate, "apply", dict(
            revision=2, edits=manual.requests[1:], verify=True))
        self.assertFalse(reply["isError"], observed)
        self.assertIn(fixture, observed["verified_requirements"])

        rejected = self.graph.with_name("no-safe-delegate.spg.json")
        rejected.write_bytes(self.graph.read_bytes())
        node = json.loads(rejected.read_bytes())["nodes"][str(library)]
        node["exports"] = [extra_write, writes_during_check]
        reply, updated = call(self.binary, rejected, "apply", dict(revision=1, edits=[
            dict(op="replace", id=library, node=node),
        ]))
        self.assertFalse(reply["isError"], updated)
        before = rejected.read_bytes()
        reply, refusal = call(self.binary, rejected, "deliver", dict(
            revision=2, edits=[choose], output="rejected"))
        self.assertTrue(reply["isError"], refusal)
        issue = refusal["diagnostics"][0]
        self.assertEqual(issue["code"], "no_satisfying_call")
        self.assertEqual(issue["file_effect"]["target"], entry)
        self.assertEqual(issue["file_effect"]["parameter"], src)
        self.assertEqual(rejected.read_bytes(), before)
        self.assertFalse(rejected.with_name("rejected").exists())

        result = self.success("deliver", revision=1, edits=[choose], output="copy")
        receipt = result["completed_call"]
        self.assertEqual(receipt["callee"], wanted)
        self.assertEqual(receipt["eliminated_by_file_effects"], 2)
        self.assertEqual(receipt["native_trials"], 2)
        self.assertIn(fixture, result["verified_requirements"])
        self.assertTrue({policy, guard} <= set(self.success("verify")["structural"]))

    def test_retained_policy_checks_indirect_file_writes(self):
        e = GraphEdits()
        path = e.node("parameter", name="path", ty="path")
        read_file = e.node("byte_buffer", name="input", source=e.read(path))
        reader = e.node("function", name="reader", params=[path], returns="i32",
                        body=e.node("block", statements=[read_file]), result=e.node("byte_len", buffer=read_file))
        output = e.node("parameter", name="path", ty="path")
        data = e.node("byte_buffer", name="output")
        save = e.node("save_bytes", buffer=data, path=e.read(output))
        writer = e.node("function", name="writer", params=[output], returns="i32",
                        body=e.node("block", statements=[data,save]), result=e.integer(0))
        facade_path = e.node("parameter", name="path", ty="path")
        arg = e.read(facade_path)
        forwarded = e.node("call", function=reader, args=[arg])
        facade = e.function("facade", [facade_path], forwarded)
        e.node("module", name="files", functions=[reader,writer,facade], exports=[facade])
        e.requests.append(dict(op="set_entry", entry=facade))
        assurance = e.node("requirement", statement="The façade may read and preserves its inputs",
                           retained=True, targets=[facade], allowed_file_effects=["read"])
        native = e.node("requirement", statement="Report input length", targets=[facade], exit_code=3,
                        inputs=["data"], files={"setup":{"data":"ABC"},"expect":{"data":"ABC"}})
        e.commit(self.binary,self.graph)

        overview = self.success("overview", include_file_effects=True, names=["facade"])["roots"]
        self.assertEqual(overview[0]["file_effects"], {"read":{"function":reader,"operation":read_file,
                                                              "first_call":forwarded}})
        writes = self.success("overview", file_effect="write")["roots"]
        self.assertEqual([row["id"] for row in writes], [writer])
        self.assertEqual(writes[0]["file_effects"], {"write":{"function":writer,"operation":save}})
        verified = self.success("verify")
        self.assertEqual(verified["structural"], [assurance])
        self.assertTrue(any(row["requirement"]==native and row["passed"] for row in verified["checks"]))

        baseline = self.graph.read_bytes()
        failed, body = self.tool("apply", revision=1, edits=[
            dict(op="replace", id=forwarded, node={"kind":"call","function":writer,"args":[arg]}),
        ])
        self.assertTrue(failed)
        diagnostic, = body["diagnostics"]
        self.assertEqual(diagnostic["code"], "file_effect_not_allowed")
        self.assertEqual(diagnostic["node"], assurance)
        self.assertEqual(diagnostic["file_effect"], {
            "target":facade, "effect":"write",
            "witness":{"function":writer,"operation":save,"first_call":forwarded},
        })
        self.assertEqual(self.graph.read_bytes(), baseline)

        # Keep the recursive call in a branch that the native fixture does not take.
        state = json.loads(baseline)
        extra = GraphEdits(1,state["next_id"])
        cyclic = extra.node("call", function=facade, args=[extra.read(path)])
        use = extra.node("let", name="unused", ty="i32", value=cyclic)
        branch = extra.node("if", condition=extra.node("bool", value=False),
                             then_block=extra.node("block", statements=[use]),
                             else_block=extra.node("block", statements=[]))
        reader_body = state["nodes"][str(reader)]["body"]
        self.success("apply", revision=1, verify=True, edits=[
            *extra.requests[1:], dict(op="replace",id=reader_body,
                                     node={"kind":"block","statements":[read_file,branch]}),
        ])
        reads = self.success("overview", file_effect="read")["roots"]
        self.assertEqual([row["id"] for row in reads], [reader,facade])
        self.assertEqual(reads[1]["file_effects"], overview[0]["file_effects"])

    def test_conditional_effect_follows_immutable_aliases_and_calls(self):
        e = GraphEdits()
        path = e.node("parameter", name="input", ty="path")
        selected = e.node("parameter", name="check_only", ty="bool")
        read = e.node("byte_buffer", name="data", source=e.read(path))
        permitted = e.node("block", statements=[])
        branch = e.node("if", condition=e.read(selected), then_block=permitted,
                        else_block=e.node("block", statements=[read]))
        inner = e.node("function", name="inner", params=[path, selected], returns="i32",
                       body=e.node("block", statements=[branch]), result=e.integer(0))
        outer_path = e.node("parameter", name="input", ty="path")
        outer_flag = e.node("parameter", name="check_only", ty="bool")
        alias = e.node("let", name="mode", ty="bool", value=e.read(outer_flag))
        forwarded = e.read(alias)
        delegate = e.node("call", function=inner, args=[e.read(outer_path), forwarded])
        body = e.node("block", statements=[alias])
        outer = e.node("function", name="outer", params=[outer_path, outer_flag], returns="i32",
                       body=body, result=delegate)
        policy = e.node("requirement", statement="Checks open no input file", retained=True,
                        targets=[outer], allowed_file_effects=dict(when=dict(parameter=outer_flag, equals=True), allow=[]))
        e.commit(self.binary, self.graph)
        self.assertEqual(self.success("verify")["structural"], [policy])
        before = self.graph.read_bytes()
        rejected, result = self.tool("apply", revision=1, edits=[
            dict(op="replace", id=forwarded, node=dict(kind="bool", value=False)),
        ])
        self.assertTrue(rejected, result)
        diagnostic, = result["diagnostics"]
        self.assertEqual(diagnostic["node"], policy)
        self.assertEqual(diagnostic["file_effect"]["witness"],
                         dict(function=inner, operation=read, first_call=delegate))
        self.assertEqual(self.graph.read_bytes(), before)

        recursion = GraphEdits(1, e.next_id)
        next_call = recursion.node("call", function=inner, args=[
            recursion.read(path), recursion.node("bool", value=False),
        ])
        local = recursion.node("let", name="recursive_result", ty="i32", value=next_call)
        rejected, result = self.tool("apply", revision=1, edits=[
            *recursion.requests[1:],
            dict(op="replace", id=permitted, node=dict(kind="block", statements=[local])),
        ])
        self.assertTrue(rejected, result)
        self.assertEqual(result["diagnostics"][0]["file_effect"]["witness"]["operation"], read)
        self.assertEqual(self.graph.read_bytes(), before)

        update = GraphEdits(1, e.next_id)
        mutate = update.node("set", binding=alias, value=update.node("bool", value=False))
        rewrite = dict(op="replace", id=body, node=dict(kind="block", statements=[alias, mutate]))
        edits = [*update.requests[1:], rewrite]
        rejected, result = self.tool("apply", revision=1, edits=edits)
        self.assertTrue(rejected, result)
        self.assertEqual(result["diagnostics"][0]["code"], "file_effect_not_allowed")
        saved = self.graph.with_name("old.spg.json")
        saved.write_bytes(before)
        self.success("apply", revision=1, edits=[
            *edits, dict(op="set_requirement_retained", id=policy, retained=False),
            dict(op="remove", id=policy),
        ])
        review = self.success("review", base=saved.name, section="prior_rules", revision=2)
        row, = review["items"]
        self.assertEqual(row["id"], policy)
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["diagnostics"][0]["code"], "file_effect_not_allowed")

    def test_conditional_effect_still_checks_eager_operands_and_typed_scope(self):
        e = GraphEdits()
        path = e.node("parameter", name="input", ty="path")
        data = e.node("byte_buffer", name="data", source=e.read(path))
        read = e.node("function", name="read", params=[path], returns="bool",
                      body=e.node("block", statements=[data]), result=e.node("bool", value=True))
        out = e.node("parameter", name="output", ty="path")
        flag = e.node("parameter", name="pending", ty="bool")
        eager = e.node("call", function=read, args=[e.read(out)])
        expression = e.binary("and", e.node("bool", value=False), eager)
        buffer = e.node("byte_buffer", name="will_not_exist")
        save = e.node("save_bytes", buffer=buffer, path=e.read(out))
        branch = e.node("if", condition=expression,
                        then_block=e.node("block", statements=[buffer, save]),
                        else_block=e.node("block", statements=[]))
        outer = e.node("function", name="outer", params=[out, flag], returns="i32",
                       body=e.node("block", statements=[branch]), result=e.integer(0))
        e.commit(self.binary, self.graph)
        baseline = self.graph.read_bytes()

        def requirement(param, allow):
            return dict(op="insert", node=dict(kind="requirement", statement="Limit effects for this mode",
                        targets=[outer], retained=True,
                        allowed_file_effects=dict(when=dict(parameter=param, equals=True), allow=allow)))

        rejected, result = self.tool("apply", revision=1, edits=[requirement(out, ["read"])])
        self.assertTrue(rejected, result)
        self.assertEqual(result["diagnostics"][0]["code"], "invalid_file_effect_requirement")
        rejected, result = self.tool("apply", revision=1, edits=[requirement(flag, [])])
        self.assertTrue(rejected, result)
        self.assertEqual(result["diagnostics"][0]["file_effect"],
                         dict(effect="read", target=outer,
                              witness=dict(function=read, operation=data, first_call=eager)))
        self.assertEqual(self.graph.read_bytes(), baseline)
        self.success("apply", revision=1, edits=[requirement(flag, ["read"])])
        self.assertEqual(len(self.success("verify")["structural"]), 1)

    def test_value_branch_evaluates_only_the_selected_file_operation(self):
        e = GraphEdits()
        source = e.node("parameter", name="source", ty="path")
        data = e.node("byte_buffer", name="data", source=e.read(source))
        reader = e.node("function", name="read_input", params=[source], returns="i32",
                        body=e.node("block", statements=[data]), result=e.integer(22))
        path = e.node("parameter", name="path", ty="path")
        enabled = e.node("parameter", name="enabled", ty="bool")
        fallback = e.integer(7)
        branch = e.node("if_value", condition=e.read(enabled), when_false=fallback, returns="i32",
                        when_true=e.node("call", function=reader, args=[e.read(path)]))
        entry = e.function("choose", [path, enabled], branch)
        e.requests.append(dict(op="set_entry", entry=entry))
        e.node("requirement", statement="Disabled mode cannot read an input file", targets=[entry],
               retained=True, allowed_file_effects=dict(when=dict(parameter=enabled, equals=False), allow=[]))
        for active, code, files in ((False, 7, {}), (True, 22, {"input":"abc"})):
            e.node("requirement", statement="Execute exactly the selected branch", targets=[entry],
                   retained=True, inputs=["input", active], exit_code=code, files=dict(setup=files))
        e.commit(self.binary, self.graph)
        verification = self.success("verify")
        self.assertEqual(len(verification["structural"]), 1)
        self.assertEqual(len(verification["checks"]), 2)
        self.assertTrue(all(check["passed"] for check in verification["checks"]), verification)

        before = self.graph.read_bytes()
        failed, mismatched = self.tool("apply", revision=1, edits=[
            dict(op="replace", id=fallback, node=dict(kind="bool", value=False))])
        self.assertTrue(failed, mismatched)
        self.assertIn("type_mismatch", {item["code"] for item in mismatched["diagnostics"]})
        self.assertEqual(self.graph.read_bytes(), before)

    def test_call_compatibility_uses_path_roles_and_reports_unknowns(self):
        e = GraphEdits()
        source = e.node("parameter", name="source", ty="path")
        destination = e.node("parameter", name="destination", ty="path")
        data = e.node("byte_buffer", name="data", source=e.read(source))
        save = e.node("save_bytes", buffer=data, path=e.read(destination))
        publish = e.node("function", name="publish", returns="i32", params=[source, destination],
                         body=e.node("block", statements=[data, save]), result=e.integer(0))

        def wrapper(name, order, result=None):
            params = [e.node("parameter", name=f"arg{i}", ty="path") for i in range(2)]
            args = [e.read(params[i]) for i in order]
            forwarded = e.node("call", function=publish, args=args)
            if result is not None:
                body = e.node("block", statements=[e.node("let", name="observed", ty="i32", value=forwarded)])
                return e.node("function", name=name, returns="i32", params=params, body=body, result=result)
            return e.function(name, params, forwarded)

        compatible = wrapper("summarize", (0, 1))
        swapped = wrapper("export_snapshot", (1, 0))
        draft = wrapper("draft", (0, 1), e.node("hole", ty="i32"))
        imported = e.node("c_import", symbol="external_status", signature={"params":[], "returns":"i32"})
        external = wrapper("adapt", (0, 1), e.node("unsafe_c_call", args=[], **{"import":imported}))
        violation_before_unknown = wrapper("invalid_draft", (1, 0), e.node("hole", ty="i32"))
        different_signature = e.function("fixed", [], e.integer(42))
        module = e.node("module", name="processing", functions=[
            publish, compatible, swapped, draft, external, violation_before_unknown, different_signature,
        ], exports=[compatible, swapped, draft, external, violation_before_unknown, different_signature])
        e.commit(self.binary,self.graph)

        context = dict(parameters=["path","path"], returns="i32", allowed_file_effects=[
            {"effect":"read","argument":0}, {"effect":"write","argument":1},
        ])
        args = dict(view="public_api", module=module, for_call=context)
        before = self.graph.read_bytes()
        report = self.success("overview", **args)
        self.assertEqual(report["status"], "unknown")
        self.assertEqual(report["coverage"], dict(compatible=1, incompatible_signature=1,
                                                  forbidden_file_effect=2, unknown_file_effect=2))
        partial = self.success("overview", **dict(args, for_call={
            "allowed_file_effects":context["allowed_file_effects"],
        }))
        self.assertEqual(partial["coverage"], report["coverage"])
        self.assertEqual(partial["compatible"][0]["returns"], "i32")
        self.assertEqual([row["id"] for row in report["compatible"]], [compatible])
        self.assertEqual([(row["id"], row["reason"]) for row in report["unknown"]],
                         [(draft, "hole"), (external, "external_call")])
        self.assertEqual(report["unknown"][0]["witness"]["function"], draft)
        unique = self.success("overview", **args, names=["summarize","export_snapshot","fixed"])
        self.assertEqual(unique["status"], "unique")
        self.assertEqual(unique["entry"], dict(id=compatible, name="summarize", module=module))
        refused = self.success("overview", **args, names=["export_snapshot","invalid_draft"])
        self.assertEqual(refused["status"], "no_match")
        self.assertEqual([item["target"] for item in refused["forbidden"]], [swapped, violation_before_unknown])
        self.assertEqual(refused["forbidden"][0]["witness"]["function"], publish)
        self.assertEqual(refused["forbidden"][0]["argument"], 1)
        broad = dict(context, allowed_file_effects=["read","write"])
        ambiguous = self.success("overview", **dict(args, for_call=broad), names=["summarize","export_snapshot"])
        self.assertEqual(ambiguous["status"], "ambiguous")

        failing_inputs = [
            dict(args, for_call=dict(context, parameters=["i32","path"])),
            dict(args, for_call=dict(context, allowed_file_effects=[dict(effect="write", argument=2)])),
            dict(args, for_call=dict(context, allowed_file_effects=["read", "read"])),
            dict(args, after=compatible),
            dict(args, view="public_c_api"),
        ]
        for request in failing_inputs:
            with self.subTest(request=request):
                failed, response = self.tool("overview", **request)
                self.assertTrue(failed, response)
        self.assertEqual(self.graph.read_bytes(), before)

    def test_public_api_keeps_current_effects_separate_from_declared_scope(self):
        e = GraphEdits()
        a = e.node("parameter", name="input", ty="path")
        b = e.node("parameter", name="input", ty="path")
        first = e.function("process", [a], e.integer(0))
        second = e.function("preview", [b], e.node("hole", ty="i32"))
        module = e.node("module", name="data", functions=[first, second], exports=[first, second])
        direct = e.node("requirement", statement="Per-function allowances", targets=[first,second],
                        allowed_file_effects=[dict(effect="read",parameter=a),dict(effect="read",parameter=b)])
        extra = [e.node("requirement", statement=f"Draft allowance {i}", targets=[module],
                        allowed_file_effects=["read","write"]) for i in range(4)]
        retained = e.node("requirement", statement="Input is never written by a released call",
                          targets=[module], retained=True, allowed_file_effects=[dict(effect="read",argument=0)])
        e.commit(self.binary,self.graph)

        report = self.success("overview", view="public_api", names=["process"], include_file_effects=True)
        self.assertEqual(report["file_contracts"]["count"], 6)
        self.assertEqual(report["file_contracts"]["items"][0],
                         dict(id=retained, retained=True, selected_targets=[module], permission_count=1,
                              allowed_file_effects=[dict(effect="read",argument=0)]))
        self.assertEqual(report["file_contracts"]["items"][1],
                         dict(id=direct, retained=False, selected_targets=[first], permission_count=1,
                              allowed_file_effects=[dict(effect="read",parameter=a)]))
        self.assertEqual([row["id"] for row in report["file_contracts"]["items"]], [retained,direct,*extra[:2]])
        self.assertEqual(report["functions"][0]["file_effects"], {})
        self.assertNotIn("nodes", report)
        other = self.success("overview", view="public_api", names=["preview"], include_file_effects=True)
        self.assertIn("pending", other["functions"][0]["file_effects"])
        self.assertEqual(other["file_contracts"]["items"][0], report["file_contracts"]["items"][0])
        self.assertNotIn(retained, self.success("verify").get("structural", []))
        # The first page describes the declaration even while an affected export is pending.
        self.assertIn(retained, {row["requirement"] for row in self.success("verify")["pending_file_effects"]})
        eligible = dict(parameters=["path"], returns="i32", allowed_file_effects=[dict(effect="read",argument=0)])
        analyzed = self.success("overview", view="public_api", names=["process"], for_call=eligible)
        self.assertEqual(analyzed["status"], "unique")
        proof = self.success("overview", view="public_api", names=["process"],
                             for_call=dict(eligible, require_retained=True))
        self.assertEqual(proof["status"], "unknown")
        item, = proof["unknown"]
        self.assertEqual(item["file_contract"], retained)
        self.assertEqual(item["file_policy_evidence"], dict(
            target=module, allowed_file_effects=[dict(effect="read", argument=0)], permission_count=1))
        self.assertEqual(item["pending"]["target"], second)

    def test_retained_call_proof_distinguishes_positions_from_node_identity(self):
        e = GraphEdits()
        a = e.node("parameter", name="input", ty="path")
        b = e.node("parameter", name="input", ty="path")
        stable_position = e.function("start", [a], e.integer(0))
        stable_identity = e.function("start", [b], e.integer(0))
        one = e.node("module", name="position", functions=[stable_position], exports=[stable_position])
        e.node("module", name="identity", functions=[stable_identity], exports=[stable_identity])
        policy = e.node("requirement", statement="Read the first path position", targets=[one],
                        retained=True, allowed_file_effects=[dict(effect="read",argument=0)])
        e.node("requirement", statement="Read the original path parameter", targets=[stable_identity],
               retained=True, allowed_file_effects=[dict(effect="read",parameter=b)])
        e.commit(self.binary, self.graph)
        args = dict(view="public_api", names=["start"])
        use = dict(parameters=["path"], returns="i32", require_retained=True)
        positional = self.success("overview", **args, for_call=dict(use, allowed_file_effects=[dict(effect="read",argument=0)]))
        self.assertEqual(positional["status"], "unique")
        self.assertEqual(positional["entry"], dict(id=stable_position, module=one, name="start",
                                                  module_name="position", file_contract=policy,
                                                  file_policy_evidence=dict(target=one, permission_count=1,
                                                      allowed_file_effects=[dict(effect="read", argument=0)])))
        self.assertEqual(positional["coverage"]["missing_retained_file_policy"], 1)
        without_type = self.success("overview", **args, for_call=dict(
            require_retained=True, allowed_file_effects=[dict(effect="read",argument=0)]))
        self.assertEqual(without_type["status"], "unique")
        self.assertEqual(without_type["entry"], positional["entry"] | {
            "parameters":[{"name":"input","type":"path"}], "returns":"i32",
        })
        any_read = self.success("overview", **args, for_call=dict(use, allowed_file_effects=["read"]))
        self.assertEqual(any_read["status"], "ambiguous")
        self.assertEqual(any_read["coverage"]["missing_retained_file_policy"], 0)
        direct = next(item["file_policy_evidence"] for item in any_read["compatible"]
                      if item["id"] == stable_identity)
        self.assertEqual(direct, dict(target=stable_identity, permission_count=1,
                                     allowed_file_effects=[dict(effect="read", parameter=b)]))
        no_files = self.success("overview", **args, for_call=dict(use, allowed_file_effects=[]))
        self.assertEqual(no_files["status"], "no_match")
        self.assertEqual(no_files["coverage"]["missing_retained_file_policy"], 2)
        inferred = self.success("overview", **args, for_call=dict(use, require_retained=False, allowed_file_effects=[]))
        self.assertEqual(inferred["status"], "ambiguous")

    def test_retained_call_proof_bounds_the_projected_permissions(self):
        e = GraphEdits()
        params = [e.node("parameter", name=f"input{i}", ty="path") for i in range(9)]
        function = e.function("process", params, e.integer(0))
        e.node("module", name="files", functions=[function], exports=[function])
        allowed = [dict(effect="read", argument=i) for i in range(len(params))]
        requirement = e.node("requirement", statement="Only read through arguments",
                             targets=[function], retained=True, allowed_file_effects=allowed)
        e.commit(self.binary, self.graph)

        decision = self.success("overview", view="public_api", names=["process"],
                                for_call=dict(allowed_file_effects=["read"], require_retained=True))
        self.assertEqual(decision["status"], "unique")
        self.assertEqual(decision["entry"]["file_contract"], requirement)
        self.assertEqual(decision["entry"]["file_policy_evidence"], dict(
            target=function, permission_count=9, allowed_file_effects=allowed[:8]))

    def test_module_policy_checks_and_repairs_new_exports_by_position(self):
        e = GraphEdits()

        def writer(name, destination):
            params = [e.node("parameter", name=role, ty="path") for role in ("input", "output")]
            data = e.node("byte_buffer", name="contents", source=e.read(params[0]))
            path = e.read(params[destination])
            save = e.node("save_bytes", buffer=data, path=path)
            native = e.node("function", name=name, returns="i32", params=params,
                            body=e.node("block", statements=[data, save]), result=e.integer(0))
            return native, params, path

        good, params, _ = writer("copy", 1)
        next_export, new_params, path_of_write = writer("publish", 0)
        wrong_type = e.function("status", [], e.integer(0))
        members = [good, next_export, wrong_type]
        module_node = dict(kind="module", name="storage", functions=members, exports=[good])
        module = e.node(**module_node)
        other = e.node("module", name="other", functions=[], exports=[])
        policy = e.node("requirement", statement="Use the designated input and output for every public storage API",
                        targets=[module], retained=True, allowed_file_effects=[
                            dict(effect="read",argument=0), dict(effect="write",argument=1),
                        ])
        e.requests.append(dict(op="set_entry",entry=good))
        example = e.node("requirement", statement="The input survives the copy", targets=[good], exit_code=0,
                         inputs=["source","destination"], files={"setup":{"source":"ABC"},
                             "expect":{"source":"ABC","destination":"ABC"}})
        e.commit(self.binary, self.graph)
        self.assertEqual(self.success("verify", strict=True)["structural"], [policy])

        initial = self.graph.read_bytes()
        pending_export = dict(op="export_function", module=module, function=next_export)
        failed, result = self.tool("apply", revision=1, edits=[pending_export])
        self.assertTrue(failed, result)
        diagnostic, = result["diagnostics"]
        self.assertEqual(diagnostic["code"], "file_path_not_allowed")
        self.assertEqual(diagnostic["node"], policy)
        self.assertEqual(diagnostic["file_effect"]["target"], next_export)
        self.assertEqual(diagnostic["file_effect"]["parameter"], new_params[0])
        self.assertEqual(self.graph.read_bytes(), initial)

        failed, result = self.tool("apply", revision=1, edits=[
            dict(pending_export, function=wrong_type),
        ])
        self.assertTrue(failed, result)
        self.assertEqual(result["diagnostics"][0]["code"], "invalid_file_effect_requirement")
        self.assertIn(f"function {wrong_type}", result["diagnostics"][0]["message"])
        self.assertEqual(self.graph.read_bytes(), initial)

        failed, result = self.tool("apply", revision=1, edits=[dict(pending_export, module=other)])
        self.assertTrue(failed, result)
        self.assertEqual(result["diagnostics"][0]["code"], "function_owned_by_module")
        self.assertEqual(self.graph.read_bytes(), initial)

        invalid_rule = dict(kind="requirement", statement="An ID cannot apply to all current or future exports",
                            targets=[module], allowed_file_effects=[dict(effect="read",parameter=params[0])])
        failed, result = self.tool("apply", revision=1, edits=[dict(op="insert", node=invalid_rule)])
        self.assertTrue(failed, result)
        self.assertEqual(result["diagnostics"][0]["code"], "invalid_file_effect_requirement")
        self.assertEqual(self.graph.read_bytes(), initial)

        repaired = self.success("apply", revision=1, verify=True, edits=[
            pending_export, dict(op="enforce_file_policy", requirement=policy),
        ])
        self.assertEqual(repaired["verified_requirements"], [example])
        published, routed = repaired["refactorings"]
        self.assertEqual(published["exported_function"], dict(module=module, function=next_export))
        self.assertEqual(routed["routed_file_operations"], 1)
        graph = json.loads(self.graph.read_bytes())
        self.assertEqual(graph["nodes"][str(module)]["functions"], members)
        self.assertEqual(graph["nodes"][str(module)]["exports"], [good,next_export])
        self.assertEqual(graph["nodes"][str(path_of_write)], dict(kind="read", binding=new_params[1]))
        self.assertEqual(self.success("verify", strict=True)["structural"], [policy])

    def test_prior_module_policy_checks_an_export_added_after_retirement(self):
        e = GraphEdits()
        good = e.function("inspect", [], e.integer(0))
        path = e.node("parameter", name="path", ty="path")
        data = e.node("byte_buffer", name="data", source=e.read(path))
        new = e.node("function", name="inspect_file", params=[path], returns="i32",
                     body=e.node("block", statements=[data]), result=e.integer(0))
        module_node = dict(kind="module", name="inspection", functions=[good,new], exports=[good])
        module = e.node(**module_node)
        requirement = e.node("requirement", statement="The inspection module does no file I/O",
                             targets=[module], allowed_file_effects=[], retained=True)
        e.commit(self.binary, self.graph)
        old = self.graph.with_name("approved.spg.json")
        old.write_bytes(self.graph.read_bytes())
        self.success("apply", revision=1, edits=[
            dict(op="set_requirement_retained", id=requirement, retained=False),
            dict(op="remove", id=requirement),
            dict(op="replace", id=module, node=dict(module_node, exports=[good,new])),
        ])
        report = self.success("review", base=old.name, section="prior_rules", revision=2)
        row, = report["items"]
        self.assertEqual(row["id"], requirement)
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["diagnostics"][0]["file_effect"]["target"], new)

    def test_hole_status_propagates_and_resolves_without_weakening_policy(self):
        e = GraphEdits()
        hole = e.node("hole", ty="i32")
        pending_function = e.function("pending", [], hole)
        first_hop = e.node("call", function=pending_function, args=[])
        outer = e.function("outer", [], first_hop)
        assurance = e.node("requirement", statement="The outer function may use neither file effect",
                           retained=True, targets=[outer], allowed_file_effects=[])
        e.commit(self.binary,self.graph)
        verification = self.success("verify")
        self.assertNotIn("structural", verification)
        witness = {"function":pending_function,"operation":hole,"first_call":first_hop}
        self.assertEqual(verification["pending_file_effects"],
                         [{"requirement":assurance, "target":outer, "witness":witness}])
        projected = self.success("overview", names=["outer"], include_file_effects=True)["roots"]
        self.assertEqual(projected[0]["file_effects"], {"pending":witness})
        self.assertEqual(self.success("verify", summary=True)["pending_file_effect_count"], 1)
        self.success("apply",revision=1,edits=[{"op":"replace","id":hole,"node":{"kind":"i32","value":0}}])
        now = self.success("verify")
        self.assertNotIn("pending_file_effects", now)
        self.assertEqual(now["structural"], [assurance])

    def test_file_origin_crosses_path_return_and_indirect_save(self):
        e = GraphEdits()
        left = e.node("parameter", name="left", ty="path")
        right = e.node("parameter", name="right", ty="path")
        flag = e.node("parameter", name="left_selected", ty="bool")
        destination = e.node("let", name="destination", ty="path", value=e.read(right))
        replacement = e.node("set", binding=destination, value=e.read(left))
        choose = e.node("if", condition=e.read(flag), then_block=e.node("block", statements=[replacement]),
                        else_block=e.node("block", statements=[]))
        selector = e.node("function", name="choose", returns="path", params=[left,right,flag],
                          body=e.node("block", statements=[destination,choose]), result=e.read(destination))
        parameter = e.node("parameter", name="output", ty="path")
        bytes_ = e.node("byte_buffer", name="empty")
        save = e.node("save_bytes", buffer=bytes_, path=e.read(parameter))
        writer = e.node("function", name="write", returns="i32", params=[parameter],
                        body=e.node("block", statements=[bytes_,save]), result=e.integer(0))
        a = e.node("parameter", name="input", ty="path")
        b = e.node("parameter", name="output", ty="path")
        c = e.node("parameter", name="choose_input", ty="bool")
        derived = e.node("call", function=selector, args=[e.read(a),e.read(b),e.read(c)])
        writes = e.node("call", function=writer, args=[derived])
        wrapper = e.function("wrapper", [a,b,c], writes)
        e.commit(self.binary,self.graph)
        observed, = self.success("overview", names=["wrapper"], include_file_paths=True)["roots"]
        witness = {"function":writer,"operation":save,"first_call":writes}
        self.assertEqual(observed["file_paths"]["write"], {
            "count":2, "origins":[{"parameter":a,"witness":witness},{"parameter":b,"witness":witness}],
        })
        rule = dict(kind="requirement", statement="Write only to the output role", targets=[wrapper],
                    allowed_file_effects=[{"effect":"write","parameter":b}], exit_code=None)
        before = self.graph.read_bytes()
        failed, result = self.tool("apply",revision=1,edits=[dict(op="insert",node=rule)])
        self.assertTrue(failed)
        diagnostic, = result["diagnostics"]
        self.assertEqual(diagnostic["code"],"file_path_not_allowed")
        self.assertEqual(diagnostic["file_effect"],dict(target=wrapper,effect="write",parameter=a,witness=witness))
        self.assertEqual(self.graph.read_bytes(), before)
        bad = dict(rule,allowed_file_effects=[{"effect":"write","parameter":parameter}])
        failed, result = self.tool("apply",revision=1,edits=[dict(op="insert",node=bad)])
        self.assertTrue(failed)
        self.assertEqual(result["diagnostics"][0]["code"],"invalid_file_effect_requirement")
        refused, evidence = self.tool("apply",revision=1,edits=[
            dict(op="insert",node=rule),dict(op="enforce_file_policy",requirement=e.next_id),
        ])
        self.assertTrue(refused)
        self.assertEqual(evidence["diagnostics"][0]["code"],"file_path_not_allowed")
        self.assertEqual(self.graph.read_bytes(), before)

    def test_unresolved_path_does_not_satisfy_a_parameter_bound(self):
        e = GraphEdits()
        target = e.node("parameter", name="output", ty="path")
        buffer = e.node("byte_buffer", name="empty")
        destination = e.node("hole", ty="path")
        save = e.node("save_bytes", buffer=buffer, path=destination)
        function = e.node("function", name="write", returns="i32", params=[target],
                          body=e.node("block", statements=[buffer,save]), result=e.integer(0))
        module = e.node("module", name="output", functions=[function], exports=[function])
        requirement = e.node("requirement", statement="Only the output can be written", retained=True,
                             targets=[function], allowed_file_effects=[{"effect":"write","parameter":target}])
        e.commit(self.binary,self.graph)
        checked = self.success("verify")
        self.assertNotIn("structural",checked)
        usage = self.success("overview", view="public_api", module=module, for_call=dict(
            parameters=["path"], returns="i32",
            allowed_file_effects=[{"effect":"write","argument":0}],
        ))
        self.assertEqual(usage["status"], "unknown")
        self.assertEqual(usage["unknown"], [dict(id=function, reason="path_origin", effect="write",
                                               witness={"function":function,"operation":save})])
        self.assertEqual(checked["pending_file_effects"], [{
            "requirement":requirement, "target":function, "effect":"write",
            "witness":{"function":function,"operation":save},
        }])
        self.success("apply",revision=1,edits=[
            dict(op="replace",id=destination,node={"kind":"read","binding":target}),
        ])
        self.assertEqual(self.success("verify")["structural"], [requirement])

    def test_reroutes_200_direct_writes_in_one_verified_policy_edit(self):
        e = GraphEdits()
        source = e.node("parameter", name="input", ty="path")
        output = e.node("parameter", name="output", ty="path")
        buffer = e.node("byte_buffer",name="data")
        append = e.node("append_byte",buffer=buffer,value=e.integer(74))
        reads = [e.read(source) for _ in range(200)]
        saves = [e.node("save_bytes",buffer=buffer,path=path) for path in reads]
        function = e.node("function",name="publish",params=[source,output],returns="i32",
                          body=e.node("block",statements=[buffer,append,*saves]),result=e.integer(0))
        e.requests.append(dict(op="set_entry",entry=function))
        native = e.node("requirement", statement="Publish while preserving input",exit_code=0,
                        targets=[function],inputs=["input.bin","output.bin"],
                        files={"setup":{"input.bin":"old"},"expect":{"input.bin":"old","output.bin":"J"}})
        e.commit(self.binary,self.graph)
        before = json.loads(self.graph.read_bytes())
        requirement = before["next_id"]
        rule = dict(kind="requirement",statement="All writes use the output argument",targets=[function],
                    allowed_file_effects=[{"effect":"write","parameter":output}],retained=True)
        result = self.success("apply",revision=1,verify=True,edits=[
            dict(op="insert",node=rule),dict(op="enforce_file_policy",requirement=requirement),
        ])
        self.assertEqual(result["verified_requirements"],[native])
        self.assertEqual(result["refactorings"],[
            dict(edit=1,requirement=requirement,routed_file_operations=200),
        ])
        after = json.loads(self.graph.read_bytes())
        changed = [int(i) for i,n in before["nodes"].items() if after["nodes"][i]!=n]
        self.assertEqual(changed,reads)
        self.assertTrue(all(after["nodes"][str(i)]==dict(kind="read",binding=output) for i in reads))

    def test_reroutes_one_caller_through_a_shared_write_chain(self):
        e = GraphEdits()
        destination = e.node("parameter", name="destination", ty="path")
        buffer = e.node("byte_buffer", name="buffer")
        append = e.node("append_byte", buffer=buffer, value=e.integer(74))
        save = e.node("save_bytes", buffer=buffer, path=e.read(destination))
        writer = e.node("function", name="writer", params=[destination], returns="i32",
                        body=e.node("block", statements=[buffer,append,save]), result=e.integer(0))
        forwarded = e.node("parameter", name="forwarded", ty="path")
        relay = e.function("relay", [forwarded], e.node("call", function=writer, args=[e.read(forwarded)]))
        original = e.node("parameter", name="original", ty="path")
        output = e.node("parameter", name="output", ty="path")
        wrong = e.read(original)
        entry = e.function("main", [original,output], e.node("call", function=relay, args=[wrong]))
        other_path = e.node("parameter", name="other_path", ty="path")
        e.function("other", [other_path], e.node("call", function=relay, args=[e.read(other_path)]))
        e.requests.append(dict(op="set_entry", entry=entry))
        native = e.node("requirement", statement="Publish only to the output file", targets=[entry],
                        inputs=["in","out"], exit_code=0, files={"setup":{"in":"old"},
                                                               "expect":{"in":"old","out":"J"}})
        e.commit(self.binary, self.graph)
        before = json.loads(self.graph.read_bytes())
        policy = dict(kind="requirement", statement="The output role is the sole destination", targets=[entry],
                      allowed_file_effects=[dict(effect="write",parameter=output)], retained=True)
        result = self.success("apply", revision=1, verify=True, edits=[
            dict(op="insert",node=policy),dict(op="enforce_file_policy",requirement=e.next_id),
        ])
        self.assertEqual(result["verified_requirements"], [native])
        route, = result["refactorings"]
        self.assertEqual(route["routed_file_operations"], 0)
        self.assertEqual(route["routed_call_arguments"], 1)
        after = json.loads(self.graph.read_bytes())
        self.assertEqual([int(id) for id,node in before["nodes"].items() if node!=after["nodes"].get(id)], [wrong])
        self.assertEqual(after["nodes"][str(wrong)],dict(kind="read",binding=output))

    def test_rejects_call_arguments_that_also_affect_reads_or_escape_in_paths(self):
        for returns, reads, partial in (("i32",True,False),("path",False,False),("i32",False,True)):
            with self.subTest(returns=returns, reads=reads, partial=partial):
                self.graph.unlink(missing_ok=True)
                e = GraphEdits()
                destination = e.node("parameter", name="destination", ty="path")
                init = dict(source=e.read(destination)) if reads else {}
                buffer = e.node("byte_buffer", name="buffer", **init)
                save = e.node("save_bytes", buffer=buffer, path=e.read(destination))
                result = (e.read(destination) if returns=="path" else
                          e.node("hole",ty="i32") if partial else e.integer(0))
                writer = e.node("function", name="writer", params=[destination], returns=returns,
                                body=e.node("block",statements=[buffer,save]), result=result)
                source = e.node("parameter", name="source", ty="path")
                output = e.node("parameter", name="output", ty="path")
                forwarded = e.node("call", function=writer, args=[e.read(source)])
                if returns=="path":
                    binding = e.node("let", name="path", ty="path", value=forwarded)
                    root = e.node("function", name="root", params=[source,output], returns="i32",
                                  body=e.node("block",statements=[binding]), result=e.integer(0))
                else:
                    root = e.function("root", [source,output], forwarded)
                e.commit(self.binary,self.graph)
                before = self.graph.read_bytes()
                policy = dict(kind="requirement",statement="Only publish to the output",targets=[root],
                              allowed_file_effects=["read",dict(effect="write",parameter=output)])
                failed, body = self.tool("apply",revision=1,edits=[
                    dict(op="insert",node=policy),dict(op="enforce_file_policy",requirement=e.next_id),
                ])
                self.assertTrue(failed)
                self.assertEqual(body["diagnostics"][0]["code"],"file_path_not_allowed")
                self.assertEqual(self.graph.read_bytes(),before)

    def test_routing_preserves_evaluation_of_a_computed_path(self):
        e = GraphEdits()
        param = e.node("parameter",name="path",ty="path")
        read = e.node("byte_buffer",name="data",source=e.read(param))
        selector = e.node("function",name="read_first",params=[param],returns="path",
                          body=e.node("block",statements=[read]),result=e.read(param))
        source = e.node("parameter",name="input",ty="path")
        out = e.node("parameter",name="output",ty="path")
        alternate = e.node("parameter",name="alternate",ty="path")
        computed = e.node("call",function=selector,args=[e.read(source)])
        buffer = e.node("byte_buffer",name="empty")
        save = e.node("save_bytes",buffer=buffer,path=computed)
        target = e.node("function",name="process",params=[source,out,alternate],returns="i32",
                        body=e.node("block",statements=[buffer,save]),result=e.integer(0))
        e.commit(self.binary,self.graph)
        before = self.graph.read_bytes()
        node = dict(kind="requirement",statement="Read input and publish only to output",targets=[target],
                    allowed_file_effects=["read",{"effect":"write","parameter":out}])
        failed,result = self.tool("apply",revision=1,edits=[
            dict(op="insert",node=node),dict(op="enforce_file_policy",requirement=e.next_id),
        ])
        self.assertTrue(failed)
        diagnostic, = result["diagnostics"]
        self.assertEqual(diagnostic["code"],"file_path_evaluation_required")
        self.assertEqual(diagnostic["node"], computed)
        self.assertEqual(self.graph.read_bytes(),before)
        node["allowed_file_effects"].append({"effect":"write","parameter":alternate})
        failed,result = self.tool("apply",revision=1,edits=[
            dict(op="insert",node=node),dict(op="enforce_file_policy",requirement=e.next_id),
        ])
        self.assertTrue(failed)
        self.assertEqual(result["diagnostics"][0]["code"],"ambiguous_file_destination")
        self.assertEqual(self.graph.read_bytes(),before)
