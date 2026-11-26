"""Keep session proof reuse conditional on the complete program and approved rule."""

import os
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.recovery.draft_recovery import exchange
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.qoi.qoi_module_proofs import checkpoint
from benchmarks.qoi.qoi_record_proof import checked


def replacement(identifier, kind, **fields):
    return dict(op="replace", id=identifier, node=dict(kind=kind, **fields))


@unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
class ProofReuseTests(unittest.TestCase):
    binary = ROOT/"target/release/mizume"

    def test_reuses_independent_proofs_and_rechecks_transitive_edits_and_approved_rule(self):
        with TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            graph = home/"proof.spg.json"
            edit = GraphEdits()
            first, second = edit.integer(1), edit.integer(2)
            sum_id = edit.binary("add", first, second)
            helper = edit.function("helper", [], sum_id)
            result = edit.node("call", function=helper, args=[])
            target = edit.function("target", [], result)
            unaffected = edit.function("other", [], edit.integer(9))
            module = edit.node("module", name="public", functions=[helper,target,unaffected],
                               exports=[target,unaffected])
            returned, = edit.parameters(["returned"])
            limit = edit.integer(10)
            expression = edit.binary("less_than", edit.read(returned), limit)
            predicate = edit.node("function", name="within_limit", params=[returned], returns="bool",
                                  body=edit.node("block", statements=[]), result=expression)
            edit.node("module", name="rules", functions=[predicate], exports=[predicate])
            edit.commit(self.binary, graph)
            git(home, "init", "--quiet")
            initial = checkpoint(graph, "Accept the original implementation and upper bound")
            checked(self.binary, graph, "apply", dict(revision=1, edits=[replacement(limit, "i32", value=3)]))
            revised = checkpoint(graph, "Approve a stricter upper bound")

            proof = dict(kind="requirement", statement="Check the approved upper bound", retained=True,
                         targets=[target], postcondition=dict(commit=initial, predicate=predicate))
            inserted = checked(self.binary, graph, "apply", dict(revision=2, edits=[
                dict(op="insert", node=proof),
                dict(op="insert", node=dict(kind="requirement", statement="Keep both public results",
                                           retained=True, targets=[module], preserve_result_from=initial)),
            ]))["inserted"]
            obligation = inserted[0]["id"]
            checked(self.binary, graph, "verify", dict(strict=True))
            opts = dict(reuse=True, summary=True)
            changed_rule = dict(proof, postcondition=dict(commit=revised, predicate=predicate))
            calls = [
                ("verify", dict(summary=True)),
                ("verify", opts),
                ("apply", dict(revision=3, verify=True, reuse=True, edits=[
                    replacement(sum_id, "binary", op="add", left=second, right=first),
                ])),
                ("verify", opts),
                ("apply", dict(revision=4, verify=True, reuse=True, edits=[
                    replacement(second, "i32", value=12),
                ])),
                ("apply", dict(revision=4, edits=[
                    dict(op="set_requirement_retained", id=obligation, retained=False),
                    dict(op="replace", id=obligation, node=changed_rule),
                ])),
                ("verify", opts),
                ("verify", dict(opts, strict=True)),
            ]
            _, events, replies = exchange(self.binary, graph, calls)
            self.assertEqual([row["result"]["isError"] for row in events],
                             [False, False, False, False, True, False, False, True])
            fresh, cached, local, refreshed, fault, _, tightened, rejected = replies
            self.assertNotIn("reused_result_equivalence_checks", fresh)
            self.assertEqual(cached["reused_result_equivalence_checks"], 2)
            self.assertEqual(cached["reused_postcondition_checks"], 1)
            for receipt in (local, refreshed):
                self.assertEqual(receipt["reused_result_equivalence_checks"], 1)
                self.assertNotIn("reused_postcondition_checks", receipt)
            self.assertEqual(fault["diagnostics"][0]["code"], "result_equivalence_failed")
            self.assertEqual(tightened["reused_result_equivalence_checks"], 2)
            self.assertNotIn("reused_postcondition_checks", tightened)
            diagnostic = rejected["diagnostics"][0]
            self.assertEqual(diagnostic["code"], "postcondition_failed")
            self.assertEqual(diagnostic["postcondition"]["base_commit"], revised)

    def test_propagates_an_equivalent_private_helper_only_when_proven(self):
        with TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            graph = home/"shared.spg.json"
            edit = GraphEdits()
            input_value, = edit.parameters(["x"])
            left, right = edit.read(input_value), edit.integer(1)
            computation = edit.binary("add",left,right)
            body = edit.node("block",statements=[])
            helper = edit.node("function",name="private",params=[input_value],body=body,
                               result=computation,returns="i32")
            callers = []
            for i in range(4):
                arg, = edit.parameters(["x"])
                result = edit.node("call",function=helper,args=[edit.read(arg)])
                callers.append(edit.function(f"public_{i}",[arg],result))
            module = edit.node("module",name="public",functions=[helper,*callers],exports=callers)
            argument, returned = edit.parameters(["x","returned"])
            expected = edit.binary("add",edit.read(argument),edit.integer(1))
            predicate = edit.node("function",name="preserves_increment",params=[argument,returned],
                returns="bool",body=edit.node("block",statements=[]),
                result=edit.binary("equal",edit.read(returned),expected))
            edit.node("module",name="spec",functions=[predicate],exports=[predicate])
            edit.commit(self.binary,graph)
            git(home,"init","--quiet")
            baseline = checkpoint(graph,"Approve the increment for all values")
            installed = checked(self.binary,graph,"apply",dict(revision=1,edits=[
                dict(op="insert",node=dict(kind="requirement",retained=True,statement="Keep public results",
                    targets=[module],preserve_result_from=baseline)),
                dict(op="insert",node=dict(kind="requirement",retained=True,statement="Increment the input",
                    targets=[callers[0]],postcondition=dict(commit=baseline,predicate=predicate))),
            ]))
            next_id = installed["inserted"][-1]["id"] + 1
            unsupported = GraphEdits(revision=3,next_id=next_id)
            loop = unsupported.node("while",condition=unsupported.node("bool",value=False),
                                    body=unsupported.node("block",statements=[]))
            opts = dict(reuse=True,summary=True)
            _, events, results = exchange(self.binary,graph,[
                ("verify",dict(summary=True)),
                ("apply",dict(revision=2,verify=True,reuse=True,edits=[
                    replacement(computation,"binary",op="add",left=right,right=left),
                ])),
                ("apply",dict(revision=3,verify=True,reuse=True,edits=unsupported.requests[1:]+[
                    replacement(body,"block",statements=[loop]),
                ])),
                ("apply",dict(revision=3,edits=[
                    replacement(computation,"binary",op="subtract",left=right,right=left),
                ])),
                ("verify",opts),
                ("verify",dict(summary=True,strict=True)),
            ])
            self.assertEqual([row["result"]["isError"] for row in events],[False,False,True,False,False,True])
            _, accepted, unproven, _, ordinary, strict = results
            self.assertEqual(accepted["reused_result_equivalence_checks"],4)
            self.assertEqual(accepted["reused_postcondition_checks"],1)
            self.assertEqual(unproven["diagnostics"][0]["code"],"result_equivalence_unresolved")
            self.assertNotIn("reused_result_equivalence_checks",ordinary)
            self.assertNotIn("reused_postcondition_checks",ordinary)
            self.assertEqual(ordinary["result_equivalence_summary"]["different"],4)
            self.assertEqual(ordinary["postconditions_summary"]["violated"],1)
            self.assertEqual(strict["diagnostics"][0]["code"],"result_equivalence_failed")
