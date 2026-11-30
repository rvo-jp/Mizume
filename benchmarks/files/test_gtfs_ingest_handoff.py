"""Keep the previous database until its replacement has a complete match."""

import json
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from benchmarks.files.gtfs_calendar.shape_publication import check_candidate


class GtfsIngestHandoffTests(unittest.TestCase):
    def test_success_exit_without_the_expected_match_count_keeps_the_previous_database(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            pending = root / "pending"
            pending.mkdir()
            candidate = pending / "candidate.duckdb"
            destination = root / "published.duckdb"
            candidate.write_bytes(b"candidate")
            destination.write_bytes(b"previous")
            args = SimpleNamespace(node="node", verifier="line-compare")
            receipt = {"matched": 1, "changed": 0, "left_only": 0,
                       "right_only": 0, "first_difference": None}
            with patch("benchmarks.files.gtfs_calendar.shape_publication.run", side_effect=[
                CompletedProcess([], 0), CompletedProcess([], 0, json.dumps(receipt).encode(), b""),
            ]):
                with self.assertRaisesRegex(ValueError, "complete match"):
                    check_candidate(args, root, candidate, root / "expected.tsv", destination, 2)
            self.assertEqual(destination.read_bytes(), b"previous")
            self.assertEqual(candidate.read_bytes(), b"candidate")

    def test_refresh_without_fare_checks_preserves_the_approved_fare_table(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            pending = root / "pending"
            pending.mkdir()
            candidate = pending / "candidate.duckdb"
            destination = root / "published.duckdb"
            candidate.write_bytes(b"candidate")
            destination.write_bytes(b"previous with fares")
            args = SimpleNamespace(node="node", verifier="line-compare")
            receipt = {"matched": 2, "changed": 0, "left_only": 0,
                       "right_only": 0, "first_difference": None}
            with patch("benchmarks.files.gtfs_calendar.shape_publication.run", side_effect=[
                CompletedProcess([], 0),
                CompletedProcess([], 0, json.dumps(receipt).encode(), b""),
                CompletedProcess([], 1, "", "use --fare-checker to retain the fares"),
            ]) as execution:
                with self.assertRaisesRegex(ValueError, "use --fare-checker"):
                    check_candidate(args, root, candidate, root / "expected.tsv", destination, 2)
            self.assertEqual(execution.call_args.args[0][-2:], [destination, "check-destination"])
            self.assertEqual(destination.read_bytes(), b"previous with fares")
            self.assertEqual(candidate.read_bytes(), b"candidate")
