"""Use passing pure observations from an explicitly approved Git snapshot."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.recovery.draft_recovery import exchange
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.recovery.literal_repair_replay import call


class ReviewEvidenceTests(unittest.TestCase):
    binary = ROOT / "target/release/mizume"

    def test_attested_baseline_reuses_only_eligible_approved_rows(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            project = root / "nested project"
            project.mkdir()
            graph = project / "program.spg.json"
            e = GraphEdits()
            value = e.integer(3)
            function = e.function("answer", [], value)
            e.node("module", name="api", functions=[function], exports=[function])
            boundary = e.node("c_export", function=function, symbol="answer", arity=0)
            pure = e.node("requirement", statement="Return three", targets=[function],
                          retained=True, expected_result=3)
            c_entry = e.node("requirement", statement="A C caller sees three", targets=[boundary],
                             retained=True, expected_result=3)
            e.node("requirement", statement="Unretained example", targets=[function], expected_result=3)
            e.commit(self.binary, graph)
            source = graph.read_bytes()
            evidence = project / "baseline evidence.json"
            git(root, "init", "--quiet")

            def commit(message):
                git(project, "add", graph.name, evidence.name)
                git(project, "commit", "--quiet", "-m", message)
                return git(project, "rev-parse", "HEAD").decode().strip()

            reply, verified = call(self.binary, graph, "verify", {"summary":True,"export_baseline_evidence":True})
            self.assertFalse(reply["isError"],verified)
            manifest = verified["baseline_evidence"]
            self.assertEqual(manifest["passed"],[pure])
            evidence.write_text(json.dumps(manifest))
            pin = commit("approve the observed baseline")
            evidence.write_text(json.dumps(dict(manifest,passed=[c_entry])))
            bad = commit("a C boundary is ineligible")
            evidence.write_text(json.dumps(dict(manifest,graph_sha256="0" * 64)))
            stale = commit("data for another approved graph")
            compiler = dict(manifest["compiler"],mizume_sha256="0" * 64)
            evidence.write_text(json.dumps(dict(manifest,compiler=compiler)))
            mismatched_compiler = commit("data for another Mizume executable")
            evidence.write_text("Working file is not an approved observation")

            before = json.loads(source)["nodes"][str(pure)]
            changes = [dict(op="set_requirement_retained",id=pure,retained=False),
                       dict(op="replace",id=pure,node=dict(before,statement="Keep returning three"))]
            reply, applied = call(self.binary,graph,"apply",dict(revision=1,edits=changes))
            self.assertFalse(reply["isError"],applied)
            inputs = dict(base_commit=pin,section="prior_examples",example_scope="affected",compare_baseline=True)
            reply, reviewed = call(self.binary,graph,"review",dict(inputs,baseline_evidence=evidence.name))
            self.assertFalse(reply["isError"],reviewed)
            row, = reviewed["items"]
            self.assertEqual(row["id"],pure)
            self.assertTrue(row["baseline_recorded"])
            self.assertTrue(row["baseline_shared"])
            self.assertEqual(row["comparison"],"passes_in_both")

            _, results, replies = exchange(self.binary,graph,[
                ("review",dict(inputs,baseline_evidence=evidence.name)),
                ("review",dict(inputs,reuse=True)),
            ])
            self.assertTrue(all(not result["result"]["isError"] for result in results),replies)
            self.assertTrue(replies[0]["items"][0]["baseline_recorded"])
            self.assertNotIn("baseline_recorded",replies[1]["items"][0])
            self.assertEqual(replies[1]["reused_native_examples"],dict(baseline=0,candidate=0))

            wrong = dict(op="replace",id=value,node=dict(kind="i32",value=4))
            reply, changed = call(self.binary,graph,"apply",dict(revision=2,edits=[wrong]))
            self.assertFalse(reply["isError"],changed)
            reply, review = call(self.binary,graph,"review",dict(inputs,baseline_evidence=evidence.name))
            self.assertFalse(reply["isError"],review)
            rows = {row["id"]:row for row in review["items"]}
            self.assertTrue(rows[pure]["baseline_recorded"])
            self.assertNotIn("baseline_shared",rows[pure])
            self.assertNotIn("baseline_recorded",rows[c_entry])
            self.assertEqual(rows[pure]["comparison"],"regression")
            self.assertEqual(rows[c_entry]["comparison"],"regression")
            self.assertEqual(rows[pure]["observation"]["actual"],4)
            self.assertEqual(rows[pure]["baseline"]["observation"]["actual"],3)

            for rejected in (bad,stale,mismatched_compiler,"HEAD"):
                request = dict(inputs,base_commit=rejected,baseline_evidence=evidence.name)
                reply, error = call(self.binary,graph,"review",request)
                self.assertTrue(reply["isError"],error)
                self.assertEqual(error["diagnostics"][0]["code"],"invalid_baseline_evidence")
            reply, error = call(self.binary,graph,"review",dict(inputs,baseline_evidence=f"../{evidence.name}"))
            self.assertTrue(reply["isError"],error)
            self.assertEqual(error["diagnostics"][0]["code"],"invalid_baseline_evidence")
