"""Exercise native line selection and its output transaction."""
import json
from pathlib import Path
from shutil import copyfile
from subprocess import run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import ROOT, call, regression_binary

COMPONENT = ROOT / "apps/jsonl-salvage/salvage.component.json"
LIBRARIES = (ROOT / "stdlib/text.spg.json", ROOT / "stdlib/io.spg.json")


class JsonlSalvageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.root = Path(temporary.name).resolve()
        for source in [COMPONENT, *LIBRARIES]:
            copyfile(source, cls.root / source.name)
        result, evidence = call(regression_binary(), cls.root / "salvage.spg.json", "deliver", dict(
            revision=0, output="jsonl-salvage",
            edits=[dict(op="assemble_component", component=COMPONENT.name)]))
        if result["isError"]:
            raise ValueError(evidence)
        cls.native_cases = evidence["verified_requirements"]
        cls.program = cls.root / "jsonl-salvage"

    def invoke(self, source, destination):
        result = run([self.program, source, destination], capture_output=True, timeout=10)
        self.assertFalse(list(self.root.glob(".mizume-output.*")))
        return result

    def test_keep_large_and_small_records_with_their_original_delimiters(self):
        self.assertEqual(len(self.native_cases), 11)
        source, destination = self.root / "input", self.root / "output"
        prefix = b"true\r\n" * 24_000
        last = b'"' + b"a" * 160_000 + b'"'
        malformed = b'"\xed\xa0\x80"\n[1,]\r\n'
        original = prefix + malformed + last
        source.write_bytes(original)
        destination.write_bytes(b"before")
        result = self.invoke(source, destination)
        self.assertEqual((result.returncode, result.stderr), (0, b""))
        self.assertEqual(json.loads(result.stdout), dict(kept=24_001, discarded=2, error=None))
        self.assertEqual(destination.read_bytes(), prefix + last)
        self.assertEqual(source.read_bytes(), original)

    def test_keep_the_old_file_after_late_input_or_output_failure(self):
        source, destination = self.root / "long-input", self.root / "old-output"
        destination.write_bytes(b"existing")
        complete = b"false\n" * 60_000
        source.write_bytes(complete + b" " * (1_048_576 + 1))
        result = self.invoke(source, destination)
        self.assertEqual((result.returncode, result.stdout), (65, b""))
        self.assertEqual(json.loads(result.stderr), dict(kept=0, discarded=0, error="limit_reached"))
        self.assertEqual(destination.read_bytes(), b"existing")

        source.write_bytes(complete)
        directory = self.root / "destination-directory"
        directory.mkdir()
        result = self.invoke(source, directory)
        self.assertEqual((result.returncode, result.stdout), (74, b""))
        self.assertEqual(json.loads(result.stderr), dict(kept=0, discarded=0, error="io_failed"))
        self.assertTrue(directory.is_dir())
        self.assertEqual(source.read_bytes(), complete)
