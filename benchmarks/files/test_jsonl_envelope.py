"""Check lossless application of a JSONL envelope with bounded atomic I/O."""
import json
from pathlib import Path
from shutil import copyfile
from subprocess import run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import ROOT, call, regression_binary


class JsonlEnvelopeTests(unittest.TestCase):
    def test_publishes_only_complete_valid_wrappers_and_keeps_each_raw_value(self):
        with TemporaryDirectory() as temporary:
            work = Path(temporary).resolve()
            items = ("apps/jsonl-envelope/envelope.component.json",
                     "stdlib/text.spg.json", "stdlib/io.spg.json")
            for name in items:
                source = ROOT / name
                copyfile(source, work / source.name)
            reply, evidence = call(regression_binary(), work / "env.spg.json", "deliver", dict(
                revision=0, output="jsonl-envelope",
                edits=[dict(op="assemble_component", component="envelope.component.json")]))
            self.assertFalse(reply["isError"], evidence)
            self.assertEqual(len(evidence["verified_requirements"]), 9)
            program = work / "jsonl-envelope"
            rows = [b'{"size":1e+0000,"key":"\\u306d"}\r', b'"' + b"A" * 190_001 + b'"',
                    b" 101.00 ", "[null,true,\"東京\"]".encode()]
            content = b"\n".join(rows)
            result = run([program, "-", "-"], cwd=work, input=content, capture_output=True, timeout=15)
            self.assertEqual((result.returncode, result.stderr), (0, b""))
            expected = b"\n".join(b'{"line":%d,"value":' % i + data + b'}'
                                   for i, data in enumerate(rows, 1))
            self.assertEqual(result.stdout, expected)
            for i, (original, output) in enumerate(zip(rows, result.stdout.split(b"\n"), strict=True), 1):
                self.assertEqual(json.loads(output), dict(line=i, value=json.loads(original)))

            output = work / "output"
            output.write_bytes(b"old output")
            invalid = content + b"\n{bad}\n"
            for destination in ("-", output):
                result = run([program, "-", destination], cwd=work, input=invalid,
                             capture_output=True, timeout=15)
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (65, b"", b'{"error":"invalid_json","line":5}\n'))
                self.assertEqual(output.read_bytes(), b"old output")
            self.assertFalse(list(work.glob(".mizume-output.*")))
