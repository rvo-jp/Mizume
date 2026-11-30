"""Verify that a staged binary copy is published only after its checks pass."""

from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.files.components import publish_component
from benchmarks.files.stl_check import controls
from benchmarks.files.stl_export import COMPONENT, validate_controls
from benchmarks.support import regression_binary


class StlExportTests(unittest.TestCase):
    def test_keeps_previous_output_on_failures_and_copies_bytes_in_place(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            publish_component(regression_binary(), directory / "export.spg.json", COMPONENT,
                              max_fold_buffer_bytes=7)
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
