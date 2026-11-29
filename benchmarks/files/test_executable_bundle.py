import hashlib
import json
import tarfile
import tempfile
import unittest
from pathlib import Path
from subprocess import run

from benchmarks.support import GraphEdits, call, regression_binary


class ExecutableBundleTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.source = self.root / "program.spg.json"
        self.binary = regression_binary()

    def edit(self, kind, **args):
        response, result = call(self.binary, self.source, kind, args)
        self.assertFalse(response["isError"], result)
        return result

    def publish(self, name):
        result = run([self.binary, "release-bundle", self.source, self.root / name],
                     capture_output=True, text=True, timeout=20)
        return result.returncode, json.loads(result.stdout)

    def seed(self, broken=False, untested=False):
        e = GraphEdits()
        src, dst = (e.node("parameter", name=name, ty="path") for name in ("source", "destination"))
        buffer = e.node("byte_buffer", name="contents", source=e.read(src))
        save = e.node("save_bytes", buffer=buffer, path=e.read(dst))
        body = e.node("block", statements=[buffer, save])
        copy = e.node("function", name="copy", params=[src, dst], returns="i32", body=body,
                      result=e.integer(0))
        e.node("requirement", retained=True, statement="Read only source and write only destination",
               targets=[copy], allowed_file_effects=[
                   dict(effect="read", parameter=src), dict(effect="write", parameter=dst)
               ])
        small, large = (e.node("executable", name=name, function=copy)
                        for name in ("copy-small", "copy-large"))
        for program, limit in ((small, 3), (large, 8)):
            e.node("requirement", retained=True, statement="Read budget of this command", targets=[program],
                   file_read_limits=[dict(parameter=src, max_bytes=limit)])
        save = e.node("requirement", retained=True, statement="Small profile copies three bytes",
                      targets=[small], exit_code=0, inputs=["input", "output"],
                      files=dict(setup={"input": "ABC"}, expect={"output": "ABC"}))
        stop = e.node("requirement", retained=True, statement="Small profile refuses a long file",
                      targets=[small], exit_code=65, inputs=["input", "output"],
                      files=dict(setup={"input": "ABCDEF", "output": "keep"}, expect={"output": "keep"}))
        allowed = None
        if not untested:
            allowed = e.node("requirement", retained=True, statement="Large profile copies six bytes",
                             targets=[large], exit_code=0, inputs=["input", "output"],
                             files=dict(setup={"input": "ABCDEF"}, expect={
                                 "output": "wrong" if broken else "ABCDEF"}))
        e.commit(self.binary, self.source)
        return copy, small, large, save, stop, allowed

    def test_independent_entry_budgets_on_one_committed_body(self):
        function, small, large, *checks = self.seed()
        initial = self.source.read_bytes()
        code, report = self.publish("release.tar")
        self.assertEqual(code, 0, report)
        self.assertEqual(report["revision"], 1)
        self.assertEqual(report["snapshot_sha256"], self.edit("overview", include_snapshot_sha256=True)["snapshot_sha256"])
        self.assertEqual(self.source.read_bytes(), initial)
        self.assertTrue(set(checks) <= set(report["verified_requirements"]))
        self.assertEqual([item["profile"] for item in report["artifacts"]], [small, large])
        self.assertEqual({item["function"] for item in report["artifacts"]}, {function})
        target = self.root / "verify"
        with tarfile.open(self.root / "release.tar") as archive:
            self.assertEqual(set(archive.getnames()), {
                "mizume-release.json", "bin/copy-small", "bin/copy-large"})
            archive.extractall(target, filter="data")
        self.assertEqual(json.loads((target / "mizume-release.json").read_text()), report)
        for artifact in report["artifacts"]:
            self.assertEqual(hashlib.sha256((target / artifact["path"]).read_bytes()).hexdigest(),
                             artifact["sha256"])
        for program, limit in (("copy-small", 3), ("copy-large", 8)):
            for length in range(0, 11):
                sample = bytes(range(length))
                (target / "src").write_bytes(sample)
                (target / "dst").write_bytes(b"preserve")
                actual = run([target / "bin" / program, "src", "dst"], cwd=target, timeout=3)
                self.assertEqual(actual.returncode, 0 if length <= limit else 65)
                self.assertEqual((target / "dst").read_bytes(),
                                 sample if length <= limit else b"preserve")
        previous = (self.root / "release.tar").read_bytes()
        code, refusal = self.publish("release.tar")
        self.assertNotEqual(code, 0, refusal)
        self.assertEqual(refusal["diagnostics"][0]["code"], "output_exists")
        self.assertEqual((self.root / "release.tar").read_bytes(), previous)

    def test_one_failed_profile_cannot_publish_a_partially_verified_archive(self):
        *_, failed = self.seed(broken=True)
        previous = self.source.read_bytes()
        code, refusal = self.publish("partial.tar")
        self.assertNotEqual(code, 0, refusal)
        self.assertEqual(refusal["diagnostics"][0]["code"], "acceptance_failed")
        self.assertEqual(refusal["diagnostics"][0]["node"], failed)
        self.assertFalse((self.root / "partial.tar").exists())
        self.assertEqual(self.source.read_bytes(), previous)

    def test_unexercised_profile_and_conflicting_names_are_rejected(self):
        _, _, large, *_ = self.seed(untested=True)
        code, refusal = self.publish("partial.tar")
        self.assertNotEqual(code, 0, refusal)
        self.assertEqual(refusal["diagnostics"][0]["code"], "no_executable_requirements")
        self.assertEqual(refusal["diagnostics"][0]["node"], large)
        self.assertFalse((self.root / "partial.tar").exists())
        graph = json.loads(self.source.read_bytes())
        node = graph["nodes"][str(large)]
        node["name"] = "COPY-SMALL"
        response, result = call(self.binary, self.source, "apply", dict(
            revision=1, edits=[dict(op="replace", id=large, node=node)]))
        self.assertTrue(response["isError"], result)
        self.assertEqual(result["diagnostics"][0]["code"], "invalid_executable_name")
