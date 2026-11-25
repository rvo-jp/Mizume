"""Keep session proof reuse conditional on the complete program and approved rule."""

import os
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest

from api_migration import GraphEdits, ROOT
from draft_recovery import exchange
from history_recovery_trials import git
from qoi_module_proofs import checkpoint
from qoi_record_proof import checked


def replacement(identifier, kind, **fields):
    return dict(op="replace", id=identifier, node=dict(kind=kind, **fields))


@unittest.skipUnless(os.environ.get("COCTRA_Z3") or which("z3"), "requires Z3")
class ProofReuseTests(unittest.TestCase):
    binary = ROOT/"target/release/coctra"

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
