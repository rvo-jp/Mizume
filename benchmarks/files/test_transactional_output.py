"""Exercise an executable's requirement to publish its output only on success."""

import json
from pathlib import Path
from subprocess import run
import tarfile
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import GraphEdits, call, commit, git, regression_binary


class TransactionalOutputTests(unittest.TestCase):
    binary = regression_binary()

    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.directory = Path(root.name).resolve()
        self.graph = self.directory / "program.spg.json"

    def seed(self):
        e = GraphEdits()
        source = e.node("parameter", name="input", ty="path")
        destination = e.node("parameter", name="output", ty="path")
        status, = e.parameters(("status",))
        buffer = e.node("byte_buffer", name="result")

        def append(value):
            return e.node("append_byte", buffer=buffer, value=value)

        def save():
            return e.node("save_bytes", buffer=buffer, path=e.read(destination))

        def when(expected, statements):
            return e.node("if", condition=e.binary("equal", e.read(status), e.integer(expected)),
                          then_block=e.node("block", statements=statements),
                          else_block=e.node("block", statements=[]))

        bad = append(e.binary("add", e.read(status), e.integer(254)))
        missing_file = e.node("byte_buffer", name="later_input", source=e.read(source))
        body = e.node("block", statements=[
            buffer, append(e.integer(65)), save(), when(2, [bad]),
            when(3, [missing_file]), when(0, [append(e.integer(66)), save()]),
        ])
        target = e.node("function", name="attempt", params=[source, destination, status],
                        returns="i32", body=body, result=e.read(status))
        normal = e.node("executable", name="immediate", function=target)
        deferred = e.node("executable", name="deferred", function=target,
                          publish_on_success=destination)
        for profile in (normal, deferred):
            e.node("requirement", statement="Success publishes the final bytes", retained=True,
                   targets=[profile], inputs=["source", "output", 0], exit_code=0,
                   files=dict(setup={"output": "initial"}, expect={"output": "AB"}))
        e.commit(self.binary, self.graph)
        return source, destination, deferred

    def test_returned_and_runtime_failures_leave_the_destination_untouched(self):
        self.seed()
        archive = self.directory / "bundle.tar"
        compiled = run([self.binary, "release-bundle", self.graph, archive],
                       capture_output=True, text=True, timeout=20)
        self.assertEqual(compiled.returncode, 0, compiled.stdout)
        with tarfile.open(archive) as package:
            package.extractall(self.directory, filter="data")
        target = self.directory / "output"
        for name, code, expected in (
            ("immediate", 0, b"AB"), ("immediate", 1, b"A"), ("immediate", 2, b"A"),
            ("immediate", 3, b"A"),
            ("deferred", 0, b"AB"), ("deferred", 1, b"keep"), ("deferred", 2, b"keep"),
            ("deferred", 3, b"keep"),
            ("deferred", 256, b"A"),
        ):
            with self.subTest(name=name, code=code):
                target.write_bytes(b"keep")
                result = run([self.directory / "bin" / name, "source", "output", str(code)],
                             cwd=self.directory, capture_output=True, timeout=5)
                self.assertEqual(result.returncode, {2: 65, 3: 74}.get(code, code % 256))
                self.assertEqual(target.read_bytes(), expected)
        target.unlink()
        result = run([self.directory / "bin" / "deferred", "source", "output", "1"],
                     cwd=self.directory, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 1)
        self.assertFalse(target.exists())
        target.mkdir()
        result = run([self.directory / "bin" / "deferred", "source", "output", "0"],
                     cwd=self.directory, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 74)
        self.assertTrue(target.is_dir())
        self.assertEqual(list(self.directory.glob(".mizume-output.*")), [])

    def test_detects_removal_of_approved_staging_when_success_examples_still_pass(self):
        _, _, deferred = self.seed()
        git(self.directory, "init", "-b", "main", "--quiet")
        baseline = commit(self.directory, "Keep output unchanged on failure")
        graph = json.loads(self.graph.read_bytes())
        profile = graph["nodes"][str(deferred)]
        del profile["publish_on_success"]
        response, body = call(self.binary, self.graph, "apply", dict(revision=1, edits=[
            dict(op="replace", id=deferred, node=profile),
        ], verify=True))
        self.assertFalse(response["isError"], body)
        self.assertEqual(len(body["verified_requirements"]), 2)
        archive = self.directory / "bundle.tar"
        compiled = run([self.binary, "release-bundle", self.graph, archive, "--base-commit", baseline],
                        capture_output=True, text=True, timeout=20)
        self.assertNotEqual(compiled.returncode, 0)
        self.assertEqual(json.loads(compiled.stdout)["diagnostics"][0]["code"],
                         "release_preservation_needs_review")
        self.assertFalse(archive.exists())

    def test_refuses_writes_through_a_different_parameter(self):
        source, destination, deferred = self.seed()
        before = self.graph.read_bytes()
        graph = json.loads(before)
        profile = graph["nodes"][str(deferred)]
        profile["publish_on_success"] = source
        response, body = call(self.binary, self.graph, "apply", dict(revision=1, edits=[
            dict(op="replace", id=deferred, node=profile),
        ]))
        self.assertTrue(response["isError"], body)
        issue, = body["diagnostics"]
        self.assertEqual(issue["code"], "output_transaction_invalid_path")
        self.assertEqual(issue["file_effect"]["parameter"], destination)
        self.assertEqual(self.graph.read_bytes(), before)
