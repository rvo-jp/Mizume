"""Check that native file acceptance cases use byte-equivalent serialized fixtures."""

from pathlib import Path
import tempfile
import unittest

import file_cli
from compare import ROOT, submit


class FileRequirementTests(unittest.TestCase):
    def test_repeated_bytes_compare_by_content_and_bound_the_decoded_size(self):
        def check(value):
            return {"inputs": ["in"], "exit_code": 0, "files": {"expect": {"out": value}}}

        repeated = {"byte": 255, "count": 2}
        for representation, same in [([255, 255], True), ([254, 254], False), (None, False)]:
            for persisted, oracle in [(repeated, representation), (representation, repeated)]:
                graph = {"revision": 1, "entry": 1, "nodes": {"2": {**check(persisted), "targets": [1]}}}
                verified = {"revision": 1, "checks": [{"requirement": 2, "passed": True}]}
                self.assertEqual(not file_cli.requirement_failures(graph, verified, [check(oracle)]), same)
                self.assertEqual(file_cli.manifest_case(check(persisted)) == file_cli.manifest_case(check(oracle)), same)
        self.assertEqual(file_cli.fixture_key({"byte": 255, "count": 0}), file_cli.fixture_key(""))
        self.assertEqual(file_cli.fixture_data(file_cli.fixture_key(repeated)), bytes([255, 255]))
        for bad in [{"byte": 256, "count": 0}, {"byte": True, "count": 1}, {"byte": 0, "count": -1},
                    {"byte": 0, "count": file_cli.MAX_BYTES + 1}, {"byte": 0, "count": 1, "other": 0}]:
            with self.assertRaises(ValueError):
                file_cli.manifest_case(check(bad))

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
