"""Select a binding by its approved predicate and preserve unresolved alternatives."""

import json
import os
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from benchmarks.support import GraphEdits, call, regression_binary
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.compatibility.qoi.qoi_module_proofs import checkpoint
from benchmarks.compatibility.qoi.qoi_record_proof import checked


@unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"),"requires Z3")
class PostconditionSynthesisTests(unittest.TestCase):
    binary = regression_binary()

    def test_integer_holes_ask_for_one_native_confirmed_result_when_ambiguous(self):
        with TemporaryDirectory() as directory:
            graph = Path(directory).resolve() / "choice.spg.json"
            rule = GraphEdits()
            scope = rule.parameters(["input", "output"])
            result = rule.node("bool", value=True)
            predicate = rule.node("function", name="allow", params=scope, returns="bool", result=result,
                                  body=rule.node("block", statements=[]))
            rule.node("module", name="rules", functions=[predicate], exports=[predicate])
            rule.commit(self.binary, graph)
            git(graph.parent, "init", "--quiet")
            approved = checkpoint(graph, "Allow either algebraic value")

            edit = GraphEdits(revision=1, next_id=rule.next_id)
            parameter, = edit.parameters(["input"])
            hole = edit.node("hole", ty="i32")
            function = edit.function("update", [parameter], edit.binary("multiply", edit.read(parameter), hole))
            edit.node("module", name="api", functions=[function], exports=[function])
            edit.node("requirement", statement="Zero remains zero", targets=[function],
                      retained=True, inputs=[0], expected_result=0)
            edit.commit(self.binary, graph)
            initial = graph.read_bytes()
            request = dict(op="complete_integer_holes", function=function, holes=[hole], min=0, max=1,
                           reference_commit=approved, predicate=predicate, require_unique_result=True)
            error, body = call(self.binary, graph, "apply", dict(revision=2, edits=[request]))
            self.assertTrue(error["isError"], body)
            [diagnostic] = body["diagnostics"]
            self.assertEqual(diagnostic["code"], "integer_holes_ambiguous")
            proof = diagnostic["result_equivalence"]
            self.assertEqual(proof["status"], "different")
            [value] = proof["inputs"]
            self.assertNotEqual(value, 0)
            self.assertEqual({proof["baseline_result"], proof["candidate_result"]}, {0, value})
            self.assertEqual(graph.read_bytes(), initial)

            client = GraphEdits(revision=2, next_id=edit.next_id)
            observed = client.node("call", function=function, args=[client.integer(2)])
            loop = client.node("while", condition=client.node("bool", value=False),
                               body=client.node("block", statements=[]))
            wrapper = client.node("function", name="hold_client_result", params=[], returns="i32",
                                  body=client.node("block", statements=[loop]), result=observed)
            client.node("module", name="client", functions=[wrapper], exports=[wrapper])
            client.node("requirement", statement="A caller still returns two", targets=[wrapper],
                        retained=True, expected_result=2)
            client.commit(self.binary, graph)
            recorded = graph.read_bytes()
            failed, rejected = call(self.binary, graph, "apply", dict(revision=3, edits=[request]))
            self.assertTrue(failed["isError"], rejected)
            self.assertEqual(rejected["diagnostics"][0]["code"], "function_example_failed")
            self.assertEqual(graph.read_bytes(), recorded)
            graph.write_bytes(initial)

            answer = dict(kind="requirement", statement="The selected input must be preserved",
                          targets=[function], retained=True, inputs=[value], expected_result=value)
            impossible = 1 if value != 1 else -1
            failed, rejected = call(self.binary, graph, "apply", dict(revision=2, edits=[
                dict(op="insert", node=dict(answer, expected_result=impossible)), request,
            ]))
            self.assertTrue(failed["isError"], rejected)
            self.assertEqual(rejected["diagnostics"][0]["code"], "integer_holes_incompatible")
            self.assertEqual(graph.read_bytes(), initial)
            accepted = checked(self.binary, graph, "apply", dict(revision=2, edits=[
                dict(op="insert", node=answer), request,
            ]))
            self.assertTrue(accepted["completed_integer_holes"]["unique_result"])
            self.assertEqual(accepted["completed_integer_holes"]["assignments"], [dict(hole=hole, value=1)])
            self.assertIn(accepted["inserted"][0]["id"], accepted["verified_requirements"])

    def test_projected_search_preserves_ambiguity_until_a_real_result_is_selected(self):
        with TemporaryDirectory() as directory:
            graph = Path(directory).resolve() / "byte-choice.spg.json"
            e = GraphEdits()
            raw, = e.parameters(["raw"])
            high = e.binary("logical_shift_right", e.read(raw), e.integer(8))
            restored = e.binary("rotate_left", high, e.integer(8))
            normalize = e.function("normalize", [raw], e.binary("subtract", e.read(raw), restored))
            params = e.parameters(["left", "right", "output"])
            predicate = e.node("function", name="allow_bytes", params=params, returns="bool",
                               result=e.node("bool", value=True), body=e.node("block", statements=[]))
            e.node("module", name="base", functions=[predicate, normalize], exports=[predicate, normalize])
            e.commit(self.binary, graph)
            git(graph.parent, "init", "--quiet")
            approved = checkpoint(graph, "Approve the range of permitted results")

            edit = GraphEdits(revision=1, next_id=e.next_id)
            params = edit.parameters(["left", "right"])
            holes = [edit.node("hole", ty="i32") for _ in params]
            terms = [edit.binary("multiply", edit.node("call", function=normalize, args=[edit.read(param)]), hole)
                     for param, hole in zip(params, holes, strict=True)]
            function = edit.function("select_sum", params, edit.binary("add", *terms))
            edit.node("module", name="api", functions=[function], exports=[function])
            edit.commit(self.binary, graph)
            before = graph.read_bytes()
            finish = dict(op="complete_integer_holes", function=function, holes=holes, min=0, max=1,
                          reference_commit=approved, predicate=predicate, require_unique_result=True)
            response, report = call(self.binary, graph, "apply", dict(revision=2, edits=[finish]))
            self.assertTrue(response["isError"], report)
            diagnostic, = report["diagnostics"]
            self.assertEqual(diagnostic["code"], "integer_holes_ambiguous")
            proof = diagnostic["result_equivalence"]
            self.assertEqual(proof["status"], "different")
            self.assertNotEqual(proof["baseline_result"], proof["candidate_result"])
            self.assertEqual(graph.read_bytes(), before)

            answer = dict(kind="requirement", statement="Keep the chosen result", targets=[function],
                          retained=True, inputs=[259, -251], expected_result=3)
            completed = checked(self.binary, graph, "apply", dict(revision=2, edits=[
                dict(op="insert", node=answer), finish,
            ]))["completed_integer_holes"]
            self.assertTrue(completed["unique_result"])
            self.assertEqual([item["value"] for item in completed["assignments"]], [1, 0])

    def test_integer_holes_learn_from_a_transitive_c_caller(self):
        with TemporaryDirectory() as directory:
            graph = Path(directory).resolve() / "caller.spg.json"
            rule = GraphEdits()
            parameters = rule.parameters(["input", "output"])
            predicate = rule.node("function", name="allow", params=parameters, returns="bool",
                                  result=rule.node("bool", value=True), body=rule.node("block", statements=[]))
            rule.node("module", name="rules", functions=[predicate], exports=[predicate])
            rule.commit(self.binary, graph)
            git(graph.parent, "init", "--quiet")
            approved = checkpoint(graph, "Approve the interval before creating the API")

            edit = GraphEdits(revision=1, next_id=rule.next_id)
            parameter, = edit.parameters(["input"])
            hole = edit.node("hole", ty="i32")
            function = edit.function("update", [parameter], edit.binary("multiply", edit.read(parameter), hole))
            edit.node("module", name="api", functions=[function], exports=[function])
            parameter, = edit.parameters(["client_input"])
            step = edit.node("call", function=function, args=[edit.read(parameter)])
            adjusted = edit.function("adjusted", [parameter], edit.binary("add", step, edit.integer(3)))
            call_adjusted = edit.node("call", function=adjusted, args=[edit.integer(2)])
            wrapper = edit.function("wrapper", [], call_adjusted)
            loop = edit.node("while", condition=edit.node("bool", value=False),
                             body=edit.node("block", statements=[]))
            zero = edit.node("call", function=function, args=[edit.integer(0)])
            looping = edit.node("function", name="looping_client", params=[], returns="i32",
                                body=edit.node("block", statements=[loop]), result=zero)
            edit.node("module", name="client", functions=[adjusted, wrapper, looping],
                      exports=[wrapper, looping])
            entry = edit.node("c_export", symbol="held_client_result", function=wrapper,
                              signature=dict(params=[], returns="u32"))
            fallback = edit.node("requirement", statement="Verify a caller outside the symbolic fragment",
                                 targets=[looping], retained=True, expected_result=0)
            saved = edit.node("requirement", statement="The C client continues to return five",
                              targets=[entry], retained=True, expected_result=5)
            direct = edit.node("requirement", statement="Zero remains zero", targets=[function],
                               retained=True, inputs=[0], expected_result=0)
            edit.commit(self.binary, graph)

            result = checked(self.binary, graph, "apply", dict(revision=2, edits=[dict(
                op="complete_integer_holes", function=function, holes=[hole], min=0, max=1,
                reference_commit=approved, predicate=predicate, require_unique_result=True)]))
            self.assertEqual(result["completed_integer_holes"]["assignments"], [dict(hole=hole, value=1)])
            self.assertTrue(result["completed_integer_holes"]["unique_result"])
            self.assertEqual(result["completed_integer_holes"]["counterexamples"], 0)
            self.assertEqual(set(result["verified_requirements"]), {saved, direct, fallback})

    def test_integer_holes_can_prove_unique_behavior_with_multiple_assignments(self):
        with TemporaryDirectory() as directory:
            graph = Path(directory).resolve() / "constant.spg.json"
            rule = GraphEdits()
            ignored, = rule.parameters(["output"])
            predicate = rule.node("function", name="allow", params=[ignored], returns="bool",
                                  result=rule.node("bool", value=True), body=rule.node("block", statements=[]))
            rule.node("module", name="rules", functions=[predicate], exports=[predicate])
            rule.commit(self.binary, graph)
            git(graph.parent, "init", "--quiet")
            approved = checkpoint(graph, "Keep the permitted output predicate")

            edit = GraphEdits(revision=1, next_id=rule.next_id)
            hole = edit.node("hole", ty="i32")
            product = edit.binary("multiply", hole, edit.integer(0))
            function = edit.function("constant", [], edit.binary("add", edit.integer(7), product))
            edit.node("module", name="api", functions=[function], exports=[function])
            edit.node("requirement", statement="The result stays seven", targets=[function],
                      retained=True, expected_result=7)
            edit.commit(self.binary, graph)
            result = checked(self.binary, graph, "apply", dict(revision=2, edits=[dict(
                op="complete_integer_holes", function=function, holes=[hole], min=-10, max=10,
                reference_commit=approved, predicate=predicate, require_unique_result=True)]))
            self.assertTrue(result["completed_integer_holes"]["unique_result"])

    def test_integer_holes_use_direct_examples_with_an_approved_predicate(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / "integer.spg.json"
            rule = GraphEdits()
            output, = rule.parameters(["output"])
            predicate = rule.node("function", name="below_nine", params=[output], returns="bool",
                                  body=rule.node("block", statements=[]),
                                  result=rule.binary("less_than", rule.read(output), rule.integer(9)))
            rule.node("module", name="rules", functions=[predicate], exports=[predicate])
            rule.commit(self.binary, graph)
            git(root, "init", "--quiet")
            approved = checkpoint(graph, "Approve the result range before constructing the API")

            edit = GraphEdits(revision=1, next_id=rule.next_id)
            hole = edit.node("hole", ty="i32")
            function = edit.function("value", [], hole)
            edit.node("module", name="api", functions=[function], exports=[function])
            example = dict(kind="requirement", statement="Return the selected value",
                           targets=[function], expected_result=7)
            requirement = edit.node(**example)
            edit.commit(self.binary, graph)
            saved = graph.read_bytes()
            completion = dict(op="complete_integer_holes", function=function, holes=[hole], min=0,
                              max=9, reference_commit=approved, predicate=predicate)
            checked(self.binary, graph, "apply", dict(revision=2, edits=[
                dict(op="replace", id=requirement, node=dict(example, expected_result=9)),
            ]))
            contradictory = graph.read_bytes()
            reply, error = call(self.binary, graph, "apply", dict(revision=3, edits=[completion]))
            self.assertTrue(reply["isError"], error)
            self.assertEqual(error["diagnostics"][0]["code"], "integer_holes_incompatible")
            self.assertEqual(graph.read_bytes(), contradictory)

            graph.write_bytes(saved)
            result = checked(self.binary, graph, "apply", dict(revision=2, edits=[completion]))
            self.assertEqual(result["completed_integer_holes"]["assignments"], [dict(hole=hole, value=7)])
            self.assertIn(requirement, result["verified_requirements"])
            self.assertEqual(result["verified_postconditions"], [result["completed_integer_holes"]["requirement"]])

    def test_integer_holes_use_existing_c_return_examples(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / "c-example.spg.json"
            rule = GraphEdits()
            ignored, output = rule.parameters(["argument", "output"])
            predicate = rule.node("function", name="below_nine", params=[ignored, output], returns="bool",
                                  body=rule.node("block", statements=[]),
                                  result=rule.binary("less_than", rule.read(output), rule.integer(9)))
            rule.node("module", name="rules", functions=[predicate], exports=[predicate])
            rule.commit(self.binary, graph)
            git(root, "init", "--quiet")
            approved = checkpoint(graph, "Approve the allowed C result range")

            edit = GraphEdits(revision=1, next_id=rule.next_id)
            parameter, = edit.parameters(["argument"])
            hole = edit.node("hole", ty="i32")
            function = edit.function("constant", [parameter], hole)
            edit.node("module", name="public", functions=[function], exports=[function])
            legacy = edit.node("c_export", symbol="legacy_constant", function=function, arity=1)
            typed = edit.node("c_export", symbol="typed_constant", function=function,
                              signature=dict(params=["u32"], returns="u32"))
            legacy_example = dict(kind="requirement", statement="Return seven through the legacy C entry",
                                  targets=[legacy], retained=True, inputs=[0], expected_result=7)
            legacy_case = edit.node(**legacy_example)
            typed_case = edit.node("requirement", statement="Return seven through the unsigned C entry",
                                   targets=[typed], retained=True, inputs=[-1], expected_result=7)
            edit.commit(self.binary, graph)
            initial = graph.read_bytes()
            completion = dict(op="complete_integer_holes", function=function, holes=[hole], min=0, max=9,
                              reference_commit=approved, predicate=predicate)
            result = checked(self.binary, graph, "apply", dict(revision=2, edits=[completion]))
            self.assertEqual(result["completed_integer_holes"]["assignments"], [dict(hole=hole, value=7)])
            self.assertEqual(set(result["verified_requirements"]), {legacy_case, typed_case})

            graph.write_bytes(initial)
            checked(self.binary, graph, "apply", dict(revision=2, edits=[
                dict(op="set_requirement_retained", id=legacy_case, retained=False),
                dict(op="replace", id=legacy_case, node=dict(legacy_example, retained=False, expected_result=9)),
            ]))
            incompatible = graph.read_bytes()
            failed, error = call(self.binary, graph, "apply", dict(revision=3, edits=[completion]))
            self.assertTrue(failed["isError"], error)
            self.assertEqual(error["diagnostics"][0]["code"], "integer_holes_incompatible")
            self.assertEqual(graph.read_bytes(), incompatible)

    def test_selects_without_examples_and_preserves_ambiguous_or_unresolved_choices(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root/"synthesis.spg.json"
            e = GraphEdits()
            input_value, = e.parameters(["value"])
            identity = e.function("identity",[input_value],e.read(input_value))
            parameter, = e.parameters(["value"])
            result = e.node("let",name="result",ty="i32",value=e.read(parameter))
            cond = e.binary("less_than",e.read(parameter),e.integer(0))
            zero = e.node("set",binding=result,value=e.integer(0))
            follow = e.node("if",condition=cond,then_block=e.node("block",statements=[zero]),
                            else_block=e.node("block",statements=[]))
            positive = e.node("function",name="positive",params=[parameter],returns="i32",
                              body=e.node("block",statements=[result,follow]),result=e.read(result))
            library = e.node("module",name="library",functions=[identity,positive],exports=[identity,positive])
            ignored,returned = e.parameters(["input","returned"])
            tested = e.binary("less_than",e.integer(-1),e.read(returned))
            predicate = e.node("function",name="nonnegative",params=[ignored,returned],returns="bool",
                               body=e.node("block",statements=[]),result=tested)
            e.node("module",name="spec",functions=[predicate],exports=[predicate])
            e.commit(self.binary,graph)
            git(root,"init","--quiet")
            approved = checkpoint(graph,"Approve the interval before declaring the API")

            edit = GraphEdits(revision=1,next_id=e.next_id)
            param, = edit.parameters(["value"])
            hole = edit.node("hole",ty="i32")
            target = edit.function("target",[param],hole)
            edit.node("module",name="api",functions=[target],exports=[target])
            requirement = edit.node("requirement",statement="The result is nonnegative",retained=True,
                                    targets=[target],postcondition=dict(commit=approved,predicate=predicate))
            edit.commit(self.binary,graph)
            saved = graph.read_bytes()
            request = dict(revision=2,edits=[dict(op="complete_call",function=target,library=library)])
            with patch.dict(os.environ,{"MIZUME_Z3":str(root/"unavailable")}):
                reply, refused = call(self.binary,graph,"apply",request)
            self.assertTrue(reply["isError"],refused)
            [diagnostic] = refused["diagnostics"]
            self.assertEqual(diagnostic["code"],"synthesis_inconclusive")
            self.assertEqual(diagnostic["postcondition"]["check"]["reason"],"solver_unavailable")
            self.assertEqual(graph.read_bytes(),saved)

            fixed = checked(self.binary,graph,"apply",request)
            info = fixed["completed_call"]
            self.assertEqual((info["callee"],info["postcondition_trials"],info["eliminated_by_postcondition"]),
                             (positive,2,1))
            self.assertEqual(info["native_trials"],0)
            self.assertEqual(fixed["verified_postconditions"],[requirement])

            graph.write_bytes(saved)
            state = json.loads(saved)
            edit = GraphEdits(revision=2,next_id=state["next_id"])
            arg, = edit.parameters(["value"])
            constant = edit.function("zero",[arg],edit.integer(0))
            candidates = [identity,positive,constant]
            patch_library = dict(op="replace",id=library,node=dict(kind="module",name="library",
                                 functions=candidates,exports=candidates))
            checked(self.binary,graph,"apply",dict(revision=2,edits=edit.requests[1:]+[patch_library]))
            before = graph.read_bytes()
            reply,ambiguous = call(self.binary,graph,"apply",dict(request,revision=3))
            self.assertTrue(reply["isError"],ambiguous)
            [diagnostic] = ambiguous["diagnostics"]
            self.assertEqual(diagnostic["code"],"ambiguous_synthesis")
            self.assertEqual(set(diagnostic["call_synthesis"]["passing"]),{positive,constant})
            self.assertEqual(graph.read_bytes(),before)

    def test_selects_a_function_returning_a_record(self):
        with TemporaryDirectory() as directory:
            root=Path(directory).resolve()
            graph=root/"records.spg.json"
            e=GraphEdits()
            field=e.node("record_field",name="value",ty="i32")
            record=e.node("record_type",name="Digit",fields=[field])
            ty=dict(record=record)
            rule_arg=e.node("parameter",name="output",ty=ty)
            field_value=e.node("record_get",value=e.read(rule_arg),field=field)
            check=e.binary("less_than",field_value,e.integer(10))
            predicate=e.node("function",name="below_ten",params=[rule_arg],returns="bool",
                             body=e.node("block",statements=[]),result=check)
            e.node("module",name="spec",functions=[predicate],exports=[predicate])
            variants=[]
            for number in (4,13):
                result=e.node("record_value",record=record,fields=[dict(field=field,value=e.integer(number))])
                variants.append(e.node("function",name=f"value_{number}",params=[],returns=ty,
                                       body=e.node("block",statements=[]),result=result))
            library=e.node("module",name="library",functions=variants,exports=variants)
            e.commit(self.binary,graph)
            git(root,"init","--quiet")
            approved=checkpoint(graph,"Approve the record condition")

            edit=GraphEdits(revision=1,next_id=e.next_id)
            hole=edit.node("hole",ty=ty)
            target=edit.node("function",name="target",params=[],returns=ty,
                             body=edit.node("block",statements=[]),result=hole)
            edit.node("module",name="api",functions=[target],exports=[target])
            obligation=edit.next_id
            edit.commit(self.binary,graph)
            result=checked(self.binary,graph,"apply",dict(revision=2,edits=[
                dict(op="insert",node=dict(kind="requirement",statement="Keep the record value below ten",
                     retained=True,targets=[target],postcondition=dict(commit=approved,predicate=predicate))),
                dict(op="complete_call",function=target,library=library)
            ]))
            self.assertEqual(result["completed_call"]["callee"],variants[0])
            self.assertEqual(result["verified_postconditions"],[obligation])

    def test_a_failed_saved_example_excludes_a_candidate_with_an_unsupported_proof(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root/"selection.spg.json"
            e = GraphEdits()
            arg, = e.parameters(["x"])
            good = e.function("identity",[arg],e.read(arg))
            ignored, = e.parameters(["x"])
            loop = e.node("while",condition=e.node("bool",value=False),
                          body=e.node("block",statements=[]))
            other = e.node("function",name="constant_after_loop",params=[ignored],returns="i32",
                           body=e.node("block",statements=[loop]),result=e.integer(19))
            library = e.node("module",name="library",functions=[good,other],exports=[good,other])
            x, result = e.parameters(["x","result"])
            rule = e.node("function",name="identity_rule",params=[x,result],returns="bool",
                          body=e.node("block",statements=[]),
                          result=e.binary("equal",e.read(x),e.read(result)))
            e.node("module",name="rules",functions=[rule],exports=[rule])
            e.commit(self.binary,graph)
            git(root,"init","--quiet")
            approved = checkpoint(graph,"Approve that each input is returned directly")

            batch = GraphEdits(revision=1,next_id=e.next_id)
            x, = batch.parameters(["x"])
            target = batch.function("target",[x],batch.node("hole",ty="i32"))
            batch.node("module",name="api",functions=[target],exports=[target])
            batch.node("requirement",statement="Keep the approved identity behavior",targets=[target],
                       retained=True,postcondition=dict(commit=approved,predicate=rule))
            example=dict(kind="requirement",statement="Check a known output",targets=[target],
                         retained=True,inputs=[19],expected_result=19)
            observed = batch.node(**example)
            batch.commit(self.binary,graph)
            select = dict(op="complete_call",function=target,library=library)

            before = graph.read_bytes()
            reply, unresolved = call(self.binary,graph,"apply",dict(revision=2,edits=[select]))
            self.assertTrue(reply["isError"],unresolved)
            [diagnostic] = unresolved["diagnostics"]
            self.assertEqual(diagnostic["code"],"synthesis_inconclusive")
            self.assertEqual(diagnostic["call_synthesis"]["inconclusive"],[other])
            self.assertEqual(diagnostic["postcondition"]["check"]["status"],"unsupported")
            self.assertEqual(graph.read_bytes(),before)

            checked(self.binary,graph,"apply",dict(revision=2,edits=[
                dict(op="set_requirement_retained",id=observed,retained=False),
                dict(op="replace",id=observed,node=dict(example,inputs=[0],expected_result=0)),
            ]))
            accepted=checked(self.binary,graph,"apply",dict(revision=3,edits=[select]))
            self.assertEqual(accepted["completed_call"]["callee"],good)
            self.assertEqual(accepted["completed_call"]["native_trials"],2)
            self.assertIn(observed,accepted["verified_requirements"])
