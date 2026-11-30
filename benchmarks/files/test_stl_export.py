"""Verify that a staged binary copy is published only after its checks pass."""

import json
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.files.components import publish_component
from benchmarks.files.stl_check import controls
from benchmarks.files.stl_export import COMPONENT, validate_controls
from benchmarks.support import call, regression_binary


class StlExportTests(unittest.TestCase):
    def test_keeps_previous_output_on_failures_and_copies_bytes_in_place(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            compiler = regression_binary()
            graph = directory / "export.spg.json"
            publish_component(compiler, graph, COMPONENT, max_fold_buffer_bytes=7)
            executable = directory / COMPONENT.parent.name
            validate_controls(directory, [[executable]])
            path = directory / "aliased.stl"
            cases = controls()
            for payload, expected in ((cases["valid"], 0), (cases["non_finite_value"], 65)):
                path.write_bytes(payload)
                command = run([executable, path, path], capture_output=True, timeout=8)
                self.assertEqual(command.returncode, expected, command)
                self.assertEqual(command.stdout, b"")
                self.assertEqual(path.read_bytes(), payload)
                self.assertFalse(list(directory.glob(".mizume-output.*")))


            before = graph.read_bytes()
            nodes = json.loads(before)["nodes"]
            fold_id, fold = next((int(identifier), node) for identifier, node in nodes.items()
                                 if node["kind"] == "fold_file")
            original_output = fold["output"]
            wrong = dict(fold, output=dict(original_output, stdout_on_dash=True))
            reply, diagnostic = call(compiler, graph, "apply", dict(
                revision=1, edits=[dict(op="replace", id=fold_id, node=wrong)]))
            self.assertTrue(reply["isError"], diagnostic)
            self.assertIn("invalid_block_copy", {item["code"] for item in diagnostic["diagnostics"]})
            self.assertEqual(graph.read_bytes(), before)

            contents = cases["valid"]
            bounded = dict(fold, output=dict(original_output, max_bytes=len(contents) - 1))
            reply, result = call(compiler, graph, "apply", dict(
                revision=1, edits=[dict(op="replace", id=fold_id, node=bounded)]))
            self.assertFalse(reply["isError"], result)
            reply, result = call(compiler, graph, "build", dict(output="bounded"))
            self.assertFalse(reply["isError"], result)
            path.write_bytes(contents)
            destination = directory / "bounded.stl"
            destination.write_bytes(b"keep")
            command = run([directory / "bounded", path, destination], capture_output=True, timeout=8)
            self.assertEqual((command.returncode, command.stdout, command.stderr),
                             (65, b"", b'{"error":"limit_reached"}\n'))
            self.assertEqual(destination.read_bytes(), b"keep")
            self.assertFalse(list(directory.glob(".mizume-output.*")))
