"""Check byte-exact masking and failure observations in the emitted CLI."""

import os
from pathlib import Path
from shutil import copyfile
from subprocess import run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import ROOT, call, observe_stop_before_eof, regression_binary

COMPONENT = ROOT / "apps/jsonl-redact/redact.component.json"
LIBRARIES = (ROOT / "stdlib/text.spg.json", ROOT / "stdlib/io.spg.json")


class JsonlRedactTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.root = Path(temporary.name).resolve()
        for source in [COMPONENT, *LIBRARIES]:
            copyfile(source, cls.root / source.name)
        reply, evidence = call(regression_binary(), cls.root / "redact.spg.json", "deliver", dict(
            revision=0, output="jsonl-redact",
            edits=[dict(op="assemble_component", component=COMPONENT.name)]))
        if reply["isError"]:
            raise ValueError(evidence)
        cls.native_cases = evidence["verified_requirements"]
        cls.program = cls.root / "jsonl-redact"

    def invoke(self, source, destination, key):
        result = run([self.program, source, destination, key], capture_output=True, timeout=10)
        self.assertFalse(list(self.root.glob(".mizume-output.*")))
        return result

    def test_masks_large_borrowed_values_and_keeps_surrounding_bytes(self):
        self.assertEqual(len(self.native_cases), 19)
        source, destination = self.root / "mixed", self.root / "masked"
        prefix = b'{"email":"\\u2600", "outer":{"email":"preserved"}}\r\n'
        prefix_out = b'{"email":null, "outer":{"email":"preserved"}}\r\n'
        tail = b'{"object": {"long":"' + b'x' * 150_000 + b'"}, "email": 7.00E-12  }'
        tail_out = tail.replace(b'7.00E-12', b'null')
        original = prefix * 7000 + tail
        source.write_bytes(original)
        destination.write_bytes(b"existing output")

        result = self.invoke(source, destination, "email")
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (0, b'{"masked":7001,"rows":7001}\n', b""))
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(destination.read_bytes(), prefix_out * 7000 + tail_out)

    def test_rejects_after_writing_multiple_windows_without_replacing_destination(self):
        source, destination = self.root / "late", self.root / "previous"
        rows = 18_000
        valid = b'{"email":"secret","record":"complete"}\n' * rows
        destination.write_bytes(b"before")

        for tail, code, error in (
            (b'{"email":0,"ema\\u0069l":1}', 65,
             b'{"error":"duplicate","line":18001}\n'),
            (b'{"email":null,"other":0,}', 65,
             b'{"error":"invalid_document","line":18001}\n'),
            (b" " * (1_048_576 + 1), 65, b'{"error":"limit_reached","line":null}\n'),
        ):
            with self.subTest(error=error):
                source.write_bytes(valid + tail)
                result = self.invoke(source, destination, "email")
                self.assertEqual((result.returncode, result.stdout, result.stderr), (code, b"", error))
                self.assertEqual(destination.read_bytes(), b"before")
                self.assertEqual(source.read_bytes(), valid + tail)

        source.write_bytes(valid)
        directory = self.root / "directory"
        directory.mkdir()
        result = self.invoke(source, directory, "email")
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (74, b"", b'{"error":"io_failed","line":null}\n'))
        self.assertTrue(directory.is_dir())
        self.assertEqual(source.read_bytes(), valid)

    def test_invalid_piped_record_cannot_replace_a_file_before_eof(self):
        destination = self.root / "prior-pipe-output"
        destination.write_bytes(b"before")
        observed = observe_stop_before_eof([self.program, "-", destination, "email"],
                                           b'{"email":"private"}\n' + b'{"email":[1,]}\n')
        self.assertEqual((observed.returncode, observed.stdout, observed.stderr),
                         (65, b"", b'{"error":"invalid_document","line":2}\n'))
        self.assertEqual(destination.read_bytes(), b"before")
        self.assertFalse(list(self.root.glob(".mizume-output.*")))

    @unittest.skipUnless(os.name == "posix", "non-UTF-8 argv is POSIX-specific")
    def test_rejects_an_invalid_key_before_opening_either_file(self):
        destination = self.root / "key-error"
        destination.write_bytes(b"before")
        result = self.invoke(self.root / "absent", destination, b"\xff")
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (64, b"", b'{"error":"invalid_key_utf8","line":null}\n'))
        self.assertEqual(destination.read_bytes(), b"before")
