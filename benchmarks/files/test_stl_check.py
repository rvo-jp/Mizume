"""Exercise real binary reads above the byte-buffer limit and across read windows."""

from io import BytesIO
import json
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
import unittest

from benchmarks.files.components import publish_component
from benchmarks.files.stl_check import (
    COMPONENT, LIMIT, check_process, controls, facet, reference, signature, validate_controls,
)
from benchmarks.support import ROOT, call, regression_binary


class BinaryStlTests(unittest.TestCase):
    def test_streams_valid_inputs_above_the_byte_buffer_limit(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            publish_component(regression_binary(), directory / "stl.spg.json", COMPONENT)
            executable = directory / "stl-check"
            validate_controls(directory, [executable])
            source = directory / "large.stl"
            count = 170_000
            source.write_bytes(signature(count) + facet() * count)
            with source.open("rb") as file:
                expected = reference(file)
            self.assertEqual(expected, (0, {"triangles": count}))
            check_process(executable, [source], expected)
            with source.open("rb") as file:
                check_process(executable, ["-"], expected, stdin=file)
            with source.open("wb") as file:
                file.truncate(LIMIT + 1)
            check_process(executable, [source], (65, {"error": "limit_reached"}))

    def test_retained_examples_run_with_seven_byte_read_windows(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            source = directory / COMPONENT.name
            copyfile(COMPONENT, source)
            copyfile(ROOT / "stdlib/io.spg.json", directory / "io.spg.json")
            executable = directory / "bounded"
            reply, result = call(regression_binary(), directory / "bounded.spg.json", "deliver", dict(
                revision=0, output=executable.name, max_fold_buffer_bytes=7,
                edits=[dict(op="assemble_component", component=source.name)]))
            self.assertFalse(reply["isError"], result)
            self.assertEqual(result["max_fold_buffer_bytes"], 7)
            for contents in controls().values():
                check_process(executable, ["-"], reference(BytesIO(contents)), input=contents)
