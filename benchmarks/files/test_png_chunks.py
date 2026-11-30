"""Protect deterministic span boundaries and PNG's final byte check."""

from io import BytesIO
import json
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
import unittest

from benchmarks.files.png_chunks import COMPONENT, check, controls, reference
from benchmarks.support import ROOT, call, observe_stop_before_eof, regression_binary


class PngChunkTests(unittest.TestCase):
    def test_checks_chunk_boundaries_and_stops_before_stdin_eof_on_trailing_bytes(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            compiler = regression_binary()
            graph = directory / "png.spg.json"
            copyfile(COMPONENT, directory / COMPONENT.name)
            copyfile(ROOT / "stdlib/io.spg.json", directory / "io.spg.json")
            copyfile(ROOT / "stdlib/png_scan.spg.json", directory / "png_scan.spg.json")
            reply, evidence = call(compiler, graph, "deliver", dict(
                revision=0, output="narrow-windows", max_fold_buffer_bytes=7,
                edits=[dict(op="assemble_component", component=COMPONENT.name)]))
            self.assertFalse(reply["isError"], evidence)
            executable = directory / "narrow-windows"
            for content in controls().values():
                check(executable, "-", reference(BytesIO(content)), input=content)
            trailing = controls()["trailing"]
            code, payload = reference(BytesIO(trailing))
            result = observe_stop_before_eof([executable, "-"], trailing, timeout=8)
            self.assertEqual((result.returncode, result.stdout, json.loads(result.stderr)),
                             (code, b"", payload))
