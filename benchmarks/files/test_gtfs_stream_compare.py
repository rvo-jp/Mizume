"""Guard the acceptance rules of the departure stream comparison."""

import asyncio
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from benchmarks.files.gtfs_calendar.stream_compare import BLOCK_SIZE, compare_streams


class StreamComparisonTests(unittest.TestCase):
    def compare(self, reference, candidate, timeout=5):
        commands = [[sys.executable, "-c", program] for program in (reference, candidate)]
        with TemporaryDirectory() as temporary:
            return asyncio.run(compare_streams(*commands, timeout=timeout, scratch=Path(temporary)))

    def test_equal_outputs_can_have_different_write_boundaries(self):
        single = f"print('x' * {BLOCK_SIZE + 17})"
        split = f"import sys; sys.stdout.write('x' * {BLOCK_SIZE}); sys.stdout.flush(); print('x' * 17)"
        result = self.compare(single, split)
        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["reference"], result["candidate"])
        self.assertEqual(result["reference"]["lines"], 1)
        self.assertEqual(result["reference"]["bytes"], BLOCK_SIZE + 18)

    def test_mismatch_reports_a_one_based_offset_for_difference_and_shorter_output(self):
        for candidate, offset in (("print('same!')", 5), ("print('same', end='')", 5)):
            with self.subTest(candidate=candidate):
                result = self.compare("print('first'); print('same')", "print('first'); " + candidate)
                self.assertEqual(result["status"], "data_mismatch")
                self.assertEqual(result["first_differing_byte"], 6 + offset)
                self.assertEqual(result["first_differing_line"], 2)

    def test_failed_producer_cannot_be_accepted_even_with_the_same_output(self):
        reference = "print('same'); print('tail')"
        for program in ("print('same')", reference):
            with self.subTest(program=program):
                result = self.compare(reference, program + "; import sys; sys.exit(5)")
                self.assertEqual(result["status"], "producer_failed")
                self.assertEqual(result["failures"][0]["side"], "candidate")
                self.assertEqual(result["failures"][0]["exit_code"], 5)

    def test_timeout_and_empty_output_are_rejected(self):
        self.assertEqual(self.compare("pass", "pass")["status"], "empty_reference")
        result = self.compare("print('same')", "import time; time.sleep(5)", timeout=0.3)
        self.assertEqual(result, {"status": "timed_out", "timeout_seconds": 0.3})

    def test_timeout_ends_a_process_group_with_stdout_open_after_its_leader_exits(self):
        child = "import time; time.sleep(30)"
        parent = f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {child!r}])"
        result = self.compare("print('same')", parent, timeout=0.5)
        self.assertEqual(result, {"status": "timed_out", "timeout_seconds": 0.5})
