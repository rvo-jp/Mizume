"""Boundary cases beyond the four native two-branch calibration cases."""
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from benchmarks.migration.api_migration import GraphEdits, ROOT, run
from benchmarks.recovery.literal_repair_replay import call


class MergeLiteralTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.binary = ROOT / "target/release/mizume"
        self.base, self.local, self.remote = [self.root / (n + ".spg.json") for n in ("base", "local", "remote")]
        graph = GraphEdits()
        self.flag = graph.node("bool", value=False)
        feature = graph.node("function", name="feature", params=[], body=graph.node("block", statements=[]),
                             returns="bool", result=self.flag)
        stable = graph.function("stable", [], graph.integer(11))
        self.target = stable
        graph.node("module", name="api", functions=[feature, stable], exports=[feature, stable])
        self.requirement = graph.node("requirement", statement="stable returns 11", targets=[stable], expected_result=11)
        graph.commit(self.binary, self.base)
        for dest in (self.local, self.remote):
            shutil.copyfile(self.base, dest)
        self.merge = {"op":"merge_literals", "base":self.base.name, "incoming":self.remote.name}

    def apply(self, graph, *edits):
        revision = json.loads(graph.read_bytes())["revision"]
        return call(self.binary, graph, "apply", {"revision":revision, "edits":list(edits)})[1]

    def test_bool_fast_forward_and_repeat(self):
        self.apply(self.remote, {"op":"replace", "id":self.flag, "node":{"kind":"bool","value":True}})
        for applied, identical in ((1, 0), (0, 1)):
            reply = self.apply(self.local, self.merge)
            self.assertEqual(reply["merged_literals"], {"applied":applied, "already_applied":identical,
                             "base_revision":1, "incoming_revision":2})
            self.assertEqual(reply["verified_requirements"], [self.requirement])
            self.assertIs(json.loads(self.local.read_bytes())["nodes"][str(self.flag)]["value"], True)

    def test_modified_contract_and_invalid_reference_keep_current(self):
        saved = self.local.read_bytes()
        requirement = json.loads(saved)["nodes"][str(self.requirement)]
        self.apply(self.remote, {"op":"replace", "id":self.requirement, "node":{**requirement,"statement":"new terms"}})
        symlink = self.root / "link.spg.json"
        symlink.symlink_to(self.base)
        for overrides, code in (({}, "unsupported_merge_change"), ({"base":symlink.name}, "load_failed"),
                                ({"incoming":"../other.spg.json"}, "invalid_merge_reference")):
            diagnostic, = self.apply(self.local, {**self.merge, **overrides})["diagnostics"]
            self.assertEqual(diagnostic["code"], code)
            self.assertEqual(self.local.read_bytes(), saved)

    def test_conflict_preserves_interactive_draft(self):
        saved = self.local.read_bytes()
        batch = [{"op":"begin","revision":1}, {"op":"insert","node":{"kind":"requirement","targets":[self.target],"statement":"draft"}},
                 {"op":"inspect","view":"draft"}, self.merge, {"op":"inspect","view":"draft"}, {"op":"rollback"}]
        code, out, _, _ = run([self.binary,"session",self.local], self.root, 30,
                              "".join(json.dumps(request) + "\n" for request in batch))
        self.assertEqual(code, 0)
        replies = list(map(json.loads, out.splitlines()))
        self.assertTrue(all(r["ok"] for i,r in enumerate(replies) if i != 3))
        self.assertEqual(replies[3]["diagnostics"][0]["code"], "incompatible_merge_base")
        self.assertEqual(replies[2], replies[4])
        self.assertEqual(self.local.read_bytes(), saved)


if __name__ == "__main__":
    unittest.main()
