"""Check the input artifacts handed to each arm before the implementation agent runs."""
import json
from pathlib import Path
import tempfile
import unittest

from benchmarks.files import file_cli
from benchmarks.files import file_report
from benchmarks.files import histogram
from benchmarks.files import rle_decode
from benchmarks.agents.compare import ARTIFACTS
from benchmarks.support import BuildError, regression_binary, submit
from benchmarks.files.tsv_compare import artifact_paths, artifact_sha256, build, provide_initial_intent, write_policy


class ProvidedIntentTests(unittest.TestCase):
    def test_publisher_detects_changed_starters_and_duplicate_ids(self):
        checks = histogram.required_checks("initial")
        row = {"input_sha256": "a" * 64, "provided_initial_checks": checks, "provided_requirement_ids": [10, 11, 12]}
        hashes = {}
        self.assertEqual(file_report.check_provided_starter(histogram.TASK, "mizume", row, hashes), [10, 11, 12])
        for changed in ({"provided_initial_checks": checks[:-1]}, {"input_sha256": "b" * 64},
                        {"provided_requirement_ids": [10, 10, 12]}):
            with self.assertRaises(ValueError):
                file_report.check_provided_starter(histogram.TASK, "mizume", {**row, **changed}, hashes)

    def test_three_arms_receive_the_same_cases_without_a_working_implementation(self):
        binary = regression_binary()
        for contract in (histogram, rle_decode):
            expected = list(map(file_cli.manifest_case, contract.required_checks("initial")))
            for arm in ARTIFACTS:
                hashes = []
                for _ in range(2):
                    with self.subTest(task=contract.TASK, arm=arm), tempfile.TemporaryDirectory() as tmp:
                        directory = Path(tmp)
                        source = directory / ARTIFACTS[arm]
                        write_policy(arm, source, binary, contract.POLICY_FUNCTION, contract.POLICY_LIMIT)
                        cases, retained = provide_initial_intent(contract, arm, source, binary)
                        self.assertEqual(list(map(file_cli.manifest_case, cases)), expected)
                        hashes.append(artifact_sha256(artifact_paths(arm, source, contract.TASK)))
                        with self.assertRaises(ValueError):
                            build(arm, source, binary, directory)
                        self.assertFalse((directory / "program").exists())
                        if arm == "mizume":
                            graph = json.loads(source.read_bytes())
                            self.assertEqual(len(retained), len(expected))
                            self.assertTrue(all(n["retained"] and graph["entry"] in n["targets"] for n in retained.values()))
                            node_id = min(map(int, retained))
                            with self.assertRaises(BuildError) as rejected:
                                submit(binary, source, [{"op": "begin", "revision": graph["revision"]},
                                                       {"op": "remove", "id": node_id}])
                            self.assertIn("retained_requirement", rejected.exception.codes)
                            self.assertEqual(json.loads(source.read_bytes()), graph)
                self.assertEqual(hashes[0], hashes[1])
