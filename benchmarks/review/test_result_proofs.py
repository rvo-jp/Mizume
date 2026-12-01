"""Check that retained return-equivalence conditions survive later publication."""

import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
from shutil import which
from subprocess import run
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from benchmarks.native.native_format import library_name
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.review.grouped_module_proofs import candidate
from benchmarks.support import GraphEdits, call, regression_binary


@unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
class RetainedEquivalenceTests(unittest.TestCase):
    binary = regression_binary()

    def test_bit_and_preserves_widened_carry_with_full_width_inputs(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / "mask.spg.json"
            edits = GraphEdits()
            value, mask = edits.parameters(["value", "mask"])
            low, high = edits.read(value), edits.read(mask)
            expanded_reads = [edits.read(parameter) for parameter in (value, mask)]
            expanded = [edits.node("size_from_u32", value=read) for read in expanded_reads]
            total = edits.binary("size_add", *expanded)
            different = edits.binary("bit_xor", low, high)
            widened = edits.node("size_from_u32", value=different)
            carry = edits.binary("size_subtract", total, widened)
            shift = edits.node("size", value=1)
            shifted = edits.binary("size_shift_right", carry, shift)
            result = edits.node("size_low_i32", value=shifted)
            function = edits.function("mask", [value, mask], result)
            edits.node("module", name="words", functions=[function], exports=[function])
            for left, right, expected in ((-1, -(1 << 31), -(1 << 31)),
                                          (-(1 << 31), 0x7fffffff, 0),
                                          (0x1ff, 0x0f0, 0x0f0)):
                edits.node("requirement", statement="Mask all 32 input bits",
                           targets=[function], retained=True,
                           inputs=[left, right], expected_result=expected)
            edits.commit(self.binary, graph)
            git(root, "init", "--quiet")
            git(root, "add", graph.name)
            git(root, "commit", "--quiet", "-m", "Keep the widened carry")
            reference = git(root, "rev-parse", "HEAD").decode().strip()

            proof = dict(op="insert", node=dict(kind="requirement", statement="Keep the mask result",
                                               targets=[function], retained=True,
                                               preserve_result_from=reference))
            mask_node = dict(kind="binary", op="bit_and", left=low, right=high)
            replace = dict(op="replace", id=result, node=mask_node)
            remove = [
                dict(op="remove", id=identifier) for identifier in
                (*expanded_reads, *expanded, total, different, widened, carry, shift, shifted)
            ]
            reply, accepted = call(self.binary, graph, "apply", dict(
                revision=1, edits=[replace, *remove, proof], verify=True))
            self.assertFalse(reply["isError"], accepted)
            self.assertEqual(accepted["verified_result_equivalence"], [edits.next_id])

            baseline = graph.read_bytes()
            candidate = GraphEdits(revision=2, next_id=edits.next_id + 1)
            previous = candidate.node(**mask_node)
            observed_bits = candidate.integer(-2)
            changed = dict(op="replace", id=result, node=dict(
                kind="binary", op="bit_and", left=previous, right=observed_bits))
            reply, refused = call(self.binary, graph, "apply", dict(
                revision=2, edits=[*candidate.requests[1:], changed], verify=True))
            self.assertTrue(reply["isError"], refused)
            self.assertIn("result_equivalence_failed", [item["code"] for item in refused["diagnostics"]])
            self.assertEqual(graph.read_bytes(), baseline)

    def test_nested_record_equivalence_replays_the_same_field_path(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / "nested.spg.json"
            e = GraphEdits()
            flag = e.node("record_field", name="flag", ty="bool")
            count = e.node("record_field", name="count", ty="i32")
            inner = e.node("record_type", name="Inner", fields=[flag, count])
            first = e.node("record_field", name="first", ty={"record": inner})
            second = e.node("record_field", name="second", ty={"record": inner})
            outer = e.node("record_type", name="Outer", fields=[second, first])
            parameter = e.node("parameter", name="input", ty={"record": outer})
            old = e.node("record_get", value=e.read(parameter), field=first)
            keep = e.node("let", name="first", ty={"record": inner}, value=old)
            number = e.node("record_get", value=e.read(keep), field=count)
            unit = e.integer(1)
            adjust = e.binary("add", number, unit)
            updated = e.node("record_update", record=inner, base=e.read(keep),
                             fields=[dict(field=count, value=adjust)])
            result = e.node("record_update", record=outer, base=e.read(parameter),
                            fields=[dict(field=first, value=updated)])
            function = e.node("function", name="next", params=[parameter], returns={"record": outer},
                              body=e.node("block", statements=[keep]), result=result)
            e.node("module", name="computation", functions=[function], exports=[function])
            e.commit(self.binary, graph)
            git(root, "init", "--quiet")
            git(root, "add", graph.name)
            git(root, "commit", "--quiet", "-m", "Approve nested computation")
            reference = git(root, "rev-parse", "HEAD").decode().strip()
            preserve = dict(op="insert", node=dict(kind="requirement", statement="Preserve both nested records",
                            targets=[function], retained=True, preserve_result_from=reference))
            relayout = dict(op="replace", id=inner, node=dict(kind="record_type", name="Inner", fields=[count, flag]))
            reply, accepted = call(self.binary, graph, "apply", dict(revision=1, verify=True,
                                   edits=[relayout, preserve]))
            self.assertFalse(reply["isError"], accepted)
            self.assertEqual(accepted["verified_result_equivalence"], [e.next_id])

            baseline = graph.read_bytes()
            changed = dict(op="replace", id=adjust, node=dict(kind="binary", op="subtract",
                           left=number, right=unit))
            reply, refused = call(self.binary, graph, "apply", dict(revision=2, verify=True, edits=[changed]))
            self.assertTrue(reply["isError"], refused)
            issue, = refused["diagnostics"]
            self.assertEqual(issue["code"], "result_equivalence_failed")
            counterexample = issue["result_equivalence"]
            old_value = counterexample["baseline_result"]["fields"]
            new_value = counterexample["candidate_result"]["fields"]
            self.assertEqual(old_value[str(second)], new_value[str(second)])
            self.assertEqual(old_value[str(first)]["fields"][str(flag)], new_value[str(first)]["fields"][str(flag)])
            self.assertNotEqual(old_value[str(first)]["fields"][str(count)], new_value[str(first)]["fields"][str(count)])
            self.assertEqual(graph.read_bytes(), baseline)

    def test_branch_value_preserves_the_result_of_a_previous_statement(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / "branch.spg.json"
            e = GraphEdits()
            flag = e.node("parameter", name="flag", ty="bool")
            init = e.integer(0)
            local = e.node("let", name="answer", ty="i32", value=init)
            condition = e.read(flag)
            yes, no = (e.integer(value) for value in (7, 3))
            set_yes = e.node("set", binding=local, value=yes)
            set_no = e.node("set", binding=local, value=no)
            yes_block = e.node("block", statements=[set_yes])
            no_block = e.node("block", statements=[set_no])
            choice = e.node("if", condition=condition, then_block=yes_block, else_block=no_block)
            body = e.node("block", statements=[local,choice])
            result = e.read(local)
            function = e.node("function", name="answer", params=[flag], returns="i32",
                              body=body, result=result)
            e.node("module", name="answers", functions=[function], exports=[function])
            e.commit(self.binary, graph)
            git(root, "init", "--quiet")
            git(root, "add", graph.name)
            git(root, "commit", "--quiet", "-m", "Keep the two observable values")
            reference = git(root, "rev-parse", "HEAD").decode().strip()
            edits = [
                dict(op="replace", id=result, node=dict(kind="if_value", condition=condition,
                                                        when_true=yes, when_false=no, returns="i32")),
                dict(op="replace", id=body, node=dict(kind="block", statements=[])),
                *(dict(op="remove", id=i) for i in (init,local,set_yes,set_no,yes_block,no_block,choice)),
                dict(op="insert", node=dict(kind="requirement", statement="Keep the result for every flag",
                                           retained=True, targets=[function], preserve_result_from=reference)),
            ]
            reply, accepted = call(self.binary, graph, "apply", dict(revision=1, verify=True, edits=edits))
            self.assertFalse(reply["isError"], accepted)
            self.assertEqual(accepted["verified_result_equivalence"], [e.next_id])
            before = graph.read_bytes()
            reply, refused = call(self.binary, graph, "apply", dict(revision=2, verify=True, edits=[
                dict(op="replace", id=no, node=dict(kind="i32", value=4))]))
            self.assertTrue(reply["isError"], refused)
            self.assertEqual(refused["diagnostics"][0]["code"], "result_equivalence_failed")
            self.assertEqual(graph.read_bytes(), before)

    def test_reuses_only_approved_identical_solver_obligations_in_a_new_process(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / "project.spg.json"
            edits = GraphEdits()
            value, = edits.parameters(["value"])
            operation = edits.binary("add", edits.read(value), edits.read(value))
            function = edits.function("compute", [value], operation)
            edits.node("module", name="api", functions=[function], exports=[function])
            boundary = edits.node("c_export", symbol="compute", function=function, arity=1)
            edits.node("requirement", statement="Keep zero as zero", targets=[boundary], retained=True,
                       inputs=[0], expected_result=0)
            edits.commit(self.binary, graph)
            git(root, "init", "--quiet")
            git(root, "add", graph.name)
            git(root, "commit", "--quiet", "-m", "Approve twice the value")
            reference = git(root, "rev-parse", "HEAD").decode().strip()
            candidate = GraphEdits(revision=1, next_id=edits.next_id)
            factor = candidate.integer(2)
            binding = candidate.read(value)
            previous = json.loads(graph.read_bytes())["nodes"][str(operation)]
            candidate.requests.extend([
                dict(op="replace", id=operation, node=dict(
                    kind="binary", op="multiply", left=binding, right=factor)),
                *(dict(op="remove", id=previous[side]) for side in ("left", "right")),
            ])
            proof = candidate.node("requirement", statement="Preserve twice the value", targets=[function],
                                   retained=True, preserve_result_from=reference)
            candidate.commit(self.binary, graph)

            solver = os.environ.get("MIZUME_Z3") or which("z3")
            fresh_env = dict(os.environ, MIZUME_Z3=str(Path(solver).resolve()))
            fresh_env.pop("MIZUME_APPROVED_PROOF_RECEIPT", None)
            fresh_env.pop("MIZUME_APPROVED_PROOF_RECEIPT_SHA256", None)

            def invoke(args, env=fresh_env):
                result = run([self.binary, *args], cwd=root, env=env, capture_output=True, timeout=20)
                self.assertTrue(result.stdout, result.stderr)
                return result.returncode, json.loads(result.stdout), result.stdout

            def command(tool, args, env=fresh_env):
                return invoke(["call", graph.name, tool, json.dumps(args)], env)[:2]

            code, receipt, raw = invoke(["record-proofs", graph.name])
            self.assertEqual(code, 0, receipt)
            self.assertEqual(len(receipt["discharged"]), 1)
            archive = root / "approved-proof.json"
            archive.write_bytes(raw)
            digest = sha256(raw).hexdigest()
            approved_env = dict(fresh_env, MIZUME_APPROVED_PROOF_RECEIPT=str(archive),
                                MIZUME_APPROVED_PROOF_RECEIPT_SHA256=digest)
            checks = dict(strict=True, summary=False)
            code, fresh = command("verify", checks)
            self.assertEqual(code, 0, fresh)
            self.assertEqual(fresh["verified_result_equivalence"], [proof])
            code, reused = command("verify", checks, approved_env)
            self.assertEqual(code, 0, reused)
            self.assertEqual(reused.pop("reused_solver_checks"), 1)
            self.assertEqual(reused.pop("approved_proof_receipt_sha256"), digest)
            self.assertEqual(reused, fresh)
            before = graph.read_bytes()

            publication = dict(revision=2, edits=[], artifact="dylib", output=library_name("approved"))
            code, accepted = command("deliver", publication, approved_env)
            self.assertEqual(code, 0, accepted)
            self.assertEqual(accepted["reused_solver_checks"], 1)
            self.assertEqual(accepted["approved_proof_receipt_sha256"], digest)
            self.assertEqual(graph.read_bytes(), before)
            library = ctypes.CDLL(str(root / publication["output"]))
            self.assertEqual([library.compute(n) for n in (-15, 0, 17)], [-30, 0, 34])

            change = dict(op="replace", id=factor, node=dict(kind="i32", value=3))
            rejected = library_name("rejected")
            code, refused = command(
                "deliver", dict(publication, edits=[change], output=rejected), approved_env)
            self.assertEqual(code, 1, refused)
            self.assertEqual(refused["diagnostics"][0]["code"], "result_equivalence_failed")
            self.assertEqual(graph.read_bytes(), before)
            self.assertFalse((root / rejected).exists())
            self.assertEqual(library.compute(17), 34)

            archive.write_bytes(raw + b" ")
            code, refused = command("verify", checks, approved_env)
            self.assertEqual(code, 1, refused)
            self.assertEqual(refused["diagnostics"][0]["code"], "invalid_proof_receipt")
            archive.write_bytes(raw)
            other_solver = dict(approved_env, MIZUME_Z3="/usr/bin/true")
            code, refused = command("verify", checks, other_solver)
            self.assertEqual(code, 1, refused)
            self.assertEqual(refused["diagnostics"][0]["code"], "invalid_proof_receipt")

    def test_publication_preserves_equivalence_until_approved_revision(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / "project.spg.json"
            e = GraphEdits()
            value, = e.parameters(["value"])
            selected = e.node("let",name="result",ty="i32",value=e.read(value))
            result = e.read(selected)
            body = e.node("block",statements=[selected])
            function = e.node("function",name="compute",params=[value],returns="i32",body=body,result=result)
            e.node("module",name="api",functions=[function],exports=[function])
            boundary = e.node("c_export",function=function,symbol="compute",arity=1)
            example = e.node("requirement",statement="Preserve an ordinary invocation",targets=[boundary],
                             retained=True,inputs=[3],expected_result=3)
            e.commit(self.binary,graph)
            git(root,"init","--quiet")

            def checkpoint(message):
                git(root,"add",graph.name)
                git(root,"commit","--quiet","-m",message)
                return git(root,"rev-parse","HEAD").decode().strip()

            reference = checkpoint("Approve the original behavior")
            proof = e.next_id
            rule = dict(kind="requirement",statement="Preserve each result of the approved computation",
                        targets=[function],retained=True,preserve_result_from=reference)
            add_proof = dict(op="insert",node=rule)
            result, accepted = call(self.binary,graph,"apply",dict(revision=1,verify=True,edits=[add_proof]))
            self.assertFalse(result["isError"],accepted)
            self.assertEqual(accepted["verified_requirements"],[example])
            self.assertEqual(accepted["verified_result_equivalence"],[proof])
            approved = checkpoint("Approve proof as a release condition")
            baseline = graph.read_bytes()

            altered = GraphEdits(revision=2,next_id=proof+1)
            zero = altered.binary("equal",altered.read(value),altered.integer(0))
            assign = altered.node("set",binding=selected,value=altered.integer(255))
            if_zero = altered.node("if",condition=zero,then_block=altered.node("block",statements=[assign]),
                                  else_block=altered.node("block",statements=[]))
            alternate = [*altered.requests[1:],dict(op="replace",id=body,node=dict(kind="block",
                                                                                  statements=[selected,if_zero]))]
            publish = dict(revision=2,edits=alternate,artifact="dylib",output=library_name("proposed"))
            result, refused = call(self.binary,graph,"deliver",publish)
            self.assertTrue(result["isError"],refused)
            issue, = refused["diagnostics"]
            self.assertEqual(issue["code"],"result_equivalence_failed")
            result_details = issue["result_equivalence"]
            self.assertEqual((result_details["requirement"],result_details["base_commit"]),(proof,reference))
            self.assertEqual((result_details["inputs"],result_details["baseline_result"],result_details["candidate_result"]),
                             ([0],0,255))
            self.assertFalse((root / publish["output"]).exists())
            self.assertEqual(graph.read_bytes(),baseline)

            remove = [dict(op="set_requirement_retained",id=proof,retained=False),dict(op="remove",id=proof)]
            result, refused = call(self.binary,graph,"deliver",dict(publish,edits=alternate+remove))
            self.assertTrue(result["isError"],refused)
            self.assertEqual(refused["diagnostics"][0]["code"],"result_equivalence_requirement_changed")
            self.assertEqual(graph.read_bytes(),baseline)
            result, refused = call(self.binary,graph,"deliver",dict(publish,edits=alternate+remove,
                preserve_from=approved,plan_from=approved,revise_requirements=[proof]))
            self.assertTrue(result["isError"],refused)
            self.assertEqual(refused["diagnostics"][0]["code"],"result_equivalence_requirement_changed")
            self.assertEqual(graph.read_bytes(),baseline)

            # The approved behavior may change deliberately. Preserve the old plan ID and
            # allow the new snapshot only through the independently selected release plan.
            result, staged = call(self.binary,graph,"apply",dict(revision=2,edits=alternate))
            self.assertFalse(result["isError"],staged)
            result, verification = call(self.binary,graph,"verify",{})
            self.assertFalse(result["isError"],verification)
            self.assertTrue(all(case["passed"] for case in verification["function_checks"]))
            self.assertEqual(verification["result_equivalence"][0]["status"],"different")
            result, summary = call(self.binary,graph,"verify",dict(summary=True))
            self.assertFalse(result["isError"],summary)
            status = summary["result_equivalence_summary"]
            self.assertEqual((status["total"],status["equivalent"],status["different"],status["unresolved"]),(1,0,1,0))
            self.assertEqual(status["samples"][0]["inputs"],[0])
            gate = run([self.binary,"call",graph,"verify",'{"strict":true,"summary":true}'],
                       capture_output=True,text=True,check=False)
            self.assertNotEqual(gate.returncode,0)
            [diagnostic] = json.loads(gate.stdout)["diagnostics"]
            self.assertEqual(diagnostic["code"], "result_equivalence_failed", diagnostic)
            desired = checkpoint("Approve zero as the sentinel")
            unverified = graph.read_bytes()
            with patch.dict(os.environ, {"MIZUME_Z3": str(root / "missing-recovery-solver")}):
                reply, stopped = call(self.binary, graph, "recover", {"revision": 3})
            self.assertTrue(reply["isError"], stopped)
            [issue] = stopped["diagnostics"]
            self.assertEqual(issue["code"], "result_equivalence_unresolved")
            self.assertEqual(issue["result_equivalence"]["reason"], "solver_unavailable")
            self.assertEqual(graph.read_bytes(), unverified)
            replacement = [
                dict(op="set_requirement_retained",id=proof,retained=False),
                dict(op="replace",id=proof,node=dict(rule,preserve_result_from=desired)),
            ]
            result, staged = call(self.binary,graph,"apply",dict(revision=3,edits=replacement))
            self.assertFalse(result["isError"],staged)
            plan = checkpoint("Approve the revised proof obligation")
            graph.write_bytes(baseline)

            result, refused = call(self.binary,graph,"deliver",dict(publish,edits=alternate+replacement,
                                                                   preserve_from=approved))
            self.assertTrue(result["isError"],refused)
            self.assertEqual(refused["diagnostics"][0]["code"],"result_equivalence_requirement_changed")
            self.assertEqual(graph.read_bytes(),baseline)
            result, accepted = call(self.binary,graph,"deliver",dict(publish,edits=alternate+replacement,
                preserve_from=approved,plan_from=plan,revise_requirements=[proof]))
            self.assertFalse(result["isError"],accepted)
            self.assertEqual(accepted["artifact"]["status"],"published")
            self.assertEqual(accepted["verified_result_equivalence"],[proof])
            self.assertEqual(accepted["planned_requirements"]["satisfied"],2)
            candidate = ctypes.CDLL(str(root / publish["output"])).compute
            candidate.argtypes = [ctypes.c_int32]
            candidate.restype = ctypes.c_int32
            self.assertEqual([candidate(n) for n in (0,3,-1)],[255,3,-1])

            committed = json.loads(graph.read_bytes())
            changed = GraphEdits(3, committed["next_id"])
            left, right = changed.read(selected), changed.integer(0)
            changed.requests.append(dict(op="replace", id=committed["nodes"][str(function)]["result"],
                node=dict(kind="binary", op="add", left=left, right=right)))
            missing = library_name("missing-verifier")
            with patch.dict(os.environ,{"MIZUME_Z3":str(root / "unavailable")}):
                result, refused = call(self.binary,graph,"deliver",dict(revision=3,edits=changed.requests[1:],
                    artifact="dylib",output=missing))
            self.assertTrue(result["isError"],refused)
            self.assertEqual(refused["diagnostics"][0]["code"],"result_equivalence_unresolved")
            self.assertFalse((root / missing).exists())

    def test_equivalence_can_be_the_only_verified_requirement(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / "pure.spg.json"
            edits = GraphEdits()
            value = edits.integer(4)
            answer = edits.function("answer", [], value)
            edits.node("module",name="api",exports=[answer],functions=[answer])
            edits.commit(self.binary,graph)
            git(root,"init","--quiet")
            git(root,"add",graph.name)
            git(root,"commit","--quiet","-m","Approve the pure API")
            commit = git(root,"rev-parse","HEAD").decode().strip()
            rule = dict(kind="requirement",retained=True,statement="Return the approved value",
                        targets=[answer],preserve_result_from=commit)
            bad = dict(op="insert",node=dict(rule,preserve_result_from="HEAD"))
            result, refusal = call(self.binary,graph,"apply",dict(revision=1,edits=[bad]))
            self.assertTrue(result["isError"],refusal)
            self.assertEqual(refusal["diagnostics"][0]["code"],"invalid_result_equivalence")
            add = dict(op="insert",node=rule)
            result, accepted = call(self.binary,graph,"apply",dict(revision=1,verify=True,receipt="summary",edits=[add]))
            self.assertFalse(result["isError"],accepted)
            self.assertEqual(accepted["verified_result_equivalence_count"],1)
            self.assertEqual(accepted["verified_requirements_count"],0)
            result, report = call(self.binary,graph,"verify",dict(summary=True))
            self.assertFalse(result["isError"],report)
            self.assertEqual(report["manual_checks"],0)
            self.assertEqual(report["native_checks"],0)
            self.assertEqual(report["result_equivalence_summary"]["equivalent"],1)
            command = [self.binary,"call",graph,"verify",'{"strict":true,"summary":true}']
            valid = run(command,capture_output=True,text=True,check=True)
            self.assertEqual(json.loads(valid.stdout)["verified_result_equivalence_count"],1)
            with patch.dict(os.environ,{"MIZUME_Z3":str(root / "unavailable")}):
                exact = run(command, capture_output=True, text=True, check=True)
                self.assertEqual(json.loads(exact.stdout)["verified_result_equivalence_count"], 1)
                changed = dict(op="replace", id=value, node=dict(kind="i32", value=5))
                reply, receipt = call(self.binary, graph, "apply", dict(revision=2, edits=[changed]))
                self.assertFalse(reply["isError"], receipt)
                blocked = run(command,capture_output=True,text=True,check=False)
            self.assertNotEqual(blocked.returncode,0)
            [diagnostic] = json.loads(blocked.stdout)["diagnostics"]
            self.assertEqual(diagnostic["code"],"result_equivalence_unresolved")

    def test_module_group_reports_the_first_difference_and_requires_proof(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            project, _, requirement, functions = candidate(self.binary, root / "project", 4, "different")
            request = dict(strict=True, summary=True)
            previous = project.read_bytes()
            event, response = call(self.binary, project, "verify", request)
            self.assertTrue(event["isError"], response)
            issue, = response["diagnostics"]
            self.assertEqual(issue["code"], "result_equivalence_failed")
            evidence = issue["result_equivalence"]
            self.assertEqual((evidence["requirement"], evidence["function"]), (requirement, functions[1]))
            self.assertEqual(evidence["status"], "different")
            with patch.dict(os.environ, {"MIZUME_Z3": str(root / "unavailable-z3")}):
                event, response = call(self.binary, project, "verify", request)
            self.assertTrue(event["isError"], response)
            issue, = response["diagnostics"]
            self.assertEqual(issue["code"], "result_equivalence_unresolved")
            self.assertEqual(issue["result_equivalence"]["function"], functions[0])
            self.assertEqual(project.read_bytes(), previous)

    def test_module_obligation_uses_the_approved_set_of_public_functions(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / "scope.spg.json"
            e = GraphEdits()
            first = e.function("first",[],e.integer(1))
            second = e.function("second",[],e.integer(2))
            functions = [first,second]
            module = e.node("module",name="api",functions=functions,exports=functions)
            e.commit(self.binary,graph)
            git(root,"init","--quiet")
            git(root,"add",graph.name)
            git(root,"commit","--quiet","-m","Approve both original public results")
            approval = git(root,"rev-parse","HEAD").decode().strip()

            later = GraphEdits(revision=1,next_id=e.next_id)
            record = later.node("record_type",name="NewResult",fields=[])
            value = later.node("record_value",record=record,fields=[])
            variant = later.node("function",name="new_result",params=[],returns=dict(record=record),
                                 body=later.node("block",statements=[]),result=value)
            expanded = [*functions,variant]
            later.requests.append(dict(op="replace",id=module,node=dict(kind="module",name="api",
                                                                       functions=expanded,exports=expanded)))
            proof = later.node("requirement",statement="Keep the published module's original return values",
                               retained=True,targets=[module],preserve_result_from=approval)
            reply, accepted = call(self.binary,graph,"apply",dict(revision=1,verify=True,edits=later.requests[1:]))
            self.assertFalse(reply["isError"],accepted)
            self.assertEqual(accepted["verified_result_equivalence"],[proof])
            reply, report = call(self.binary,graph,"verify",{})
            self.assertFalse(reply["isError"],report)
            self.assertEqual([(row["module"],row["function"],row["status"]) for row in report["result_equivalence"]],
                             [(module,first,"equivalent"),(module,second,"equivalent")])

            before = graph.read_bytes()
            hidden = dict(op="replace",id=module,node=dict(kind="module",name="api",functions=expanded,
                                                          exports=[first,variant]))
            reply, refused = call(self.binary,graph,"apply",dict(revision=2,verify=True,edits=[hidden]))
            self.assertTrue(reply["isError"],refused)
            issue, = refused["diagnostics"]
            self.assertEqual(issue["code"],"result_equivalence_unresolved")
            self.assertEqual(issue["result_equivalence"]["function"],second)
            self.assertEqual(graph.read_bytes(),before)

            moved = dict(hidden,node=dict(hidden["node"],functions=[first,variant]))
            new_owner = dict(op="insert",node=dict(kind="module",name="other",
                                                functions=[second],exports=[second]))
            reply, refused = call(self.binary,graph,"apply",dict(revision=2,verify=True,edits=[moved,new_owner]))
            self.assertTrue(reply["isError"],refused)
            issue, = refused["diagnostics"]
            self.assertEqual(issue["result_equivalence"]["reason"],"required_module_export_unavailable")
            self.assertEqual(issue["result_equivalence"]["function"],second)
            self.assertEqual(graph.read_bytes(),before)

    def test_recovery_covers_callers_with_separately_approved_results(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / "project.spg.json"
            edit = GraphEdits()
            value, = edit.parameters(["value"])
            expression = edit.binary("multiply", edit.read(value), edit.integer(3))
            helper = edit.function("calculate", [value], expression)
            argument, = edit.parameters(["value"])
            public_call = edit.node("call", function=helper, args=[edit.read(argument)])
            original = edit.function("original", [argument], public_call)
            primary = edit.node("module", name="primary", functions=[helper, original], exports=[original])
            edit.commit(self.binary, graph)
            run([self.binary, "track-ids", graph], check=True, capture_output=True, timeout=10)
            git(root, "init", "--quiet")

            def checkpoint(message):
                git(root, "add", graph.name)
                git(root, "commit", "--quiet", "-m", message)
                return git(root, "rev-parse", "HEAD").decode().strip()

            def edit_current(edits, verify=False):
                revision = json.loads(graph.read_bytes())["revision"]
                reply, result = call(self.binary, graph, "apply", dict(revision=revision, edits=edits, verify=verify))
                self.assertFalse(reply["isError"], result)
                return result

            initial_approval = checkpoint("Approve the original public computation")
            state = json.loads(graph.read_bytes())
            later = GraphEdits(state["revision"], state["next_id"])
            argument, = later.parameters(["value"])
            invoke = later.node("call", function=original, args=[later.read(argument)])
            adjustment = later.integer(5)
            consumer = later.function("consumer", [argument], later.binary("add", invoke, adjustment))
            secondary = later.node("module", name="secondary", functions=[consumer], exports=[consumer])
            edit_current(later.requests[1:])
            later_approval = checkpoint("Approve a new module that uses the first")
            rules = [
                dict(op="insert", node=dict(kind="requirement", statement="Preserve the approved module",
                     targets=[module], retained=True, preserve_result_from=approval))
                for module, approval in ((primary, initial_approval), (secondary, later_approval))
            ]
            accepted = edit_current(rules, verify=True)
            accepted_nodes = json.loads(graph.read_bytes())["nodes"]
            checkpoint("Keep both independent approved contracts")

            broken = dict(op="replace", id=expression, node=dict(accepted_nodes[str(expression)], op="add"))
            fault = edit_current([broken])
            checkpoint("Save the shared regression")
            reply, recovered = call(self.binary, graph, "recover", dict(revision=fault["revision"]))
            self.assertFalse(reply["isError"], recovered)
            self.assertEqual(recovered["reference_commit"], initial_approval)
            self.assertEqual(recovered["restored_expression"]["function"], helper)
            self.assertEqual(recovered["verified_result_equivalence"], accepted["verified_result_equivalence"])
            self.assertEqual(json.loads(graph.read_bytes())["nodes"], accepted_nodes)
            checkpoint("Approve the restored computation")

            independent_fault = dict(op="replace", id=adjustment, node=dict(kind="i32", value=6))
            fault = edit_current([broken, independent_fault])
            checkpoint("Save a second regression in the consuming module")
            saved = graph.read_bytes()
            reply, refused = call(self.binary, graph, "recover", dict(revision=fault["revision"]))
            self.assertTrue(reply["isError"], refused)
            [issue] = refused["diagnostics"]
            self.assertEqual(issue["code"], "result_equivalence_failed")
            self.assertEqual(issue["result_equivalence"]["function"], consumer)
            self.assertEqual(graph.read_bytes(), saved)

            state = json.loads(graph.read_bytes())
            later = GraphEdits(state["revision"], state["next_id"])
            parameter, = later.parameters(["value"])
            invoke = later.node("call", function=original, args=[later.read(parameter)])
            unprotected = later.function("unprotected", [parameter], invoke)
            secondary_scope = dict(accepted_nodes[str(secondary)],
                                   functions=[consumer, unprotected], exports=[consumer, unprotected])
            fault = edit_current([
                *later.requests[1:],
                dict(op="replace", id=adjustment, node=accepted_nodes[str(adjustment)]),
                dict(op="replace", id=secondary, node=secondary_scope),
            ])
            checkpoint("Add a public function absent from the consuming module's approval")
            saved = graph.read_bytes()
            reply, refused = call(self.binary, graph, "recover", dict(revision=fault["revision"]))
            self.assertTrue(reply["isError"], refused)
            [issue] = refused["diagnostics"]
            self.assertEqual(issue["code"], "uncovered_recovery_boundary")
            self.assertEqual(issue["node"], unprotected)
            self.assertEqual(graph.read_bytes(), saved)

    def test_independent_module_repairs_are_atomic(self):
        for overlap in (False, True):
            with self.subTest(overlap=overlap), TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                graph = root / "project.spg.json"
                edit = GraphEdits()
                helpers, exports, expressions = [], [], []
                for name, coefficient in (("first", 3), ("second", 5)):
                    arg, = edit.parameters(["value"])
                    expression = edit.binary("multiply", edit.read(arg), edit.integer(coefficient))
                    helper = edit.function(f"{name}_helper", [arg], expression)
                    parameter, = edit.parameters(["value"])
                    invoke = edit.node("call", function=helper, args=[edit.read(parameter)])
                    public = edit.function(name, [parameter], invoke)
                    helpers.append(helper)
                    exports.append(public)
                    expressions.append(expression)
                if overlap:
                    parameter, = edit.parameters(["value"])
                    terms = [edit.node("call", function=public, args=[edit.read(parameter)]) for public in exports]
                    both = edit.function("both", [parameter], edit.binary("add", *terms))
                    exports.append(both)
                scope = edit.node("module", name="public_api", functions=[*helpers, *exports], exports=exports)
                edit.commit(self.binary, graph)
                run([self.binary, "track-ids", graph], check=True, capture_output=True, timeout=10)
                git(root, "init", "--quiet")

                def checkpoint(message):
                    git(root, "add", graph.name)
                    git(root, "commit", "--quiet", "-m", message)
                    return git(root, "rev-parse", "HEAD").decode().strip()

                approved = checkpoint("Approve the exact public results")
                state = json.loads(graph.read_bytes())
                rule = dict(kind="requirement", targets=[scope], retained=True,
                            statement="Keep the previously approved results", preserve_result_from=approved)
                reply, accepted = call(self.binary, graph, "apply", dict(
                    revision=state["revision"], verify=True, edits=[dict(op="insert", node=rule)]))
                self.assertFalse(reply["isError"], accepted)
                checkpoint("Keep the approved module condition")
                nodes = json.loads(graph.read_bytes())["nodes"]
                faults = [dict(op="replace", id=node, node=dict(nodes[str(node)], op="add"))
                          for node in expressions]
                reply, broken = call(self.binary, graph, "apply", dict(revision=accepted["revision"], edits=faults))
                self.assertFalse(reply["isError"], broken)
                checkpoint("Save both regressions")
                original = graph.read_bytes()

                request = dict(revision=broken["revision"])
                reply, single = call(self.binary, graph, "recover", request)
                self.assertTrue(reply["isError"], single)
                self.assertEqual(graph.read_bytes(), original)
                reply, recovered = call(self.binary, graph, "recover", dict(request, repair_independent=True))
                if overlap:
                    self.assertTrue(reply["isError"], recovered)
                    self.assertEqual(recovered["diagnostics"][0]["code"], "overlapping_expression_recovery")
                    self.assertEqual(graph.read_bytes(), original)
                else:
                    self.assertFalse(reply["isError"], recovered)
                    self.assertEqual(recovered["revision"], broken["revision"] + 1)
                    self.assertEqual([r["function"] for r in recovered["restored_expressions"]], helpers)
                    self.assertEqual([r["reference_commit"] for r in recovered["restored_expressions"]],
                                     [approved, approved])
                    self.assertEqual(recovered["verified_result_equivalence"],
                                     accepted["verified_result_equivalence"])
                    self.assertEqual(json.loads(graph.read_bytes())["nodes"], nodes)
