"""Check that native file acceptance cases use byte-equivalent serialized fixtures."""

from pathlib import Path
import tempfile
import unittest

import file_cli
from compare import ROOT, submit


class FileRequirementTests(unittest.TestCase):
    def test_byte_array_oracle_matches_persisted_utf8(self):
        binary = ROOT / "target/release/coctra"
        handoff = ROOT / "benchmarks/fixtures/hex-handoff-504aeb6d.spg.json"
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            source = directory / "decoder.spg.json"
            source.write_bytes(handoff.read_bytes())
            executable = directory / "decoder"
            graph, verification, _ = submit(binary, source, [
                {"op": "inspect"}, {"op": "verify"}, {"op": "compile", "output": str(executable)},
            ])
            for output, passed in (([0, 65], True), ([0, 66], False), (None, False)):
                oracle = {"inputs": ["input.hex", "output.bin"], "exit_code": 0, "files": {
                    "setup": {"input.hex": [48, 48, 52, 49]}, "expect": {"output.bin": output},
                }}
                text = {"inputs": oracle["inputs"], "exit_code": 0, "files": {
                    "setup": {"input.hex": "0041"}, "expect": {"output.bin": "\u0000A"},
                }}
                with self.subTest(output=output):
                    self.assertEqual(not file_cli.requirement_failures(graph, verification, [oracle]), passed)
                    self.assertEqual(file_cli.verify_manifest([text], [oracle], executable, directory), passed)


if __name__ == "__main__":
    unittest.main()
