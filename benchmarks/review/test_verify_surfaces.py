"""Use the same retained proof semantics over MCP, shell calls and JSON Lines."""

import json
import os
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import GraphEdits, regression_binary, run
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.compatibility.qoi.qoi_module_proofs import checkpoint
from benchmarks.compatibility.qoi.qoi_record_proof import checked


@unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
class VerifySurfaceTests(unittest.TestCase):
    binary = regression_binary()

    def test_all_entrances_report_and_enforce_the_same_stored_proof(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            path = root/"verification.spg.json"
            edit = GraphEdits()
            value = edit.integer(4)
            function = edit.function("answer",[],value)
            edit.node("module",name="api",functions=[function],exports=[function])
            edit.commit(self.binary,path)
            git(root,"init","--quiet")
            baseline = checkpoint(path,"Approve the original public result")
            installed = checked(self.binary,path,"apply",dict(revision=1,edits=[dict(op="insert",node=dict(
                kind="requirement",statement="Preserve the result",retained=True,targets=[function],
                preserve_result_from=baseline))]))
            options = dict(strict=True,summary=True)

            def shell(verify):
                code, output, _, _ = run([self.binary,"call",path,"verify",json.dumps(verify)],root,15)
                return code,json.loads(output)

            def session(*operations):
                requests = "".join(json.dumps(dict(op="verify",**options))+"\n" for options in operations)
                code, output, _, _ = run([self.binary,"session",path],root,15,requests)
                self.assertEqual(code,0)
                return [json.loads(row) for row in output.splitlines()]

            accepted = checked(self.binary,path,"verify",options)
            self.assertEqual(accepted["verified_result_equivalence_count"],1)
            self.assertEqual(accepted["native_checks"],0)
            self.assertEqual(accepted["diagnostics"],[])
            self.assertEqual(shell(options),(0,accepted))
            first,cached = session(options,dict(options,reuse=True))
            self.assertEqual(first,dict(ok=True,result=accepted))
            self.assertTrue(cached["ok"])
            self.assertEqual(cached["result"]["reused_result_equivalence_checks"],1)

            checked(self.binary,path,"apply",dict(revision=installed["revision"],edits=[dict(
                op="replace",id=value,node=dict(kind="i32",value=5))]))
            committed = path.read_bytes()
            [failure] = session(options)
            self.assertFalse(failure["ok"])
            self.assertEqual(failure["diagnostics"][0]["code"],"result_equivalence_failed")
            self.assertEqual(shell(options),(1,dict(diagnostics=failure["diagnostics"])))
            self.assertEqual(path.read_bytes(),committed)
