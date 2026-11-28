import tempfile
import unittest
from pathlib import Path

from benchmarks.migration.api_migration import ARTIFACTS
from benchmarks.support import regression_binary
from benchmarks.recovery.function_example_replay import examples
from benchmarks.migration.public_migration import all_pass, check, inject_in_copy, make_public, wrap
from benchmarks.recovery.recovery_examples import install, observe


class RecoveryExamplesTests(unittest.TestCase):
    def test_real_clients_identify_only_the_legacy_regression(self):
        binary = regression_binary()
        cases = examples(2, 1)
        for arm in ARTIFACTS:
            with self.subTest(arm=arm), tempfile.TemporaryDirectory() as tmp:
                project = Path(tmp).resolve()
                make_public(arm, project, binary, 2, 1, migrated=True)
                ids = install(arm, project, binary, cases)
                self.assertEqual(observe(arm, project, binary, cases, ids), [case[-1] for case in cases])
                # The supplied client must coexist with the grader's separate executable and substitution checks.
                self.assertTrue(all_pass(check(arm, project, binary, 2, 1, True)))
                inject_in_copy(arm, project, binary)
                self.assertEqual(observe(arm, project, binary, cases, ids),
                                 [wrap(args[0] - 3) if name == "fee" else want for _, name, args, want in cases])
