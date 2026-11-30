"""Keep the previous database until its replacement has a complete match."""

import json
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from benchmarks.files.gtfs_calendar.shape_publication import check_candidate
from benchmarks.files.gtfs_calendar.stop_times import append_stop_times, seconds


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

    def test_stop_times_append_in_numeric_key_order_and_preserve_absence(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "stop_times.txt"
            source.write_text(
                "trip_id,stop_sequence,stop_id,arrival_time,departure_time\n"
                "Z,1,C,,25:01:02\n"
                "A,010,B,24:00:00,24:00:59\n"
                "A,2,A,0:00:00,00:00:00\n",
                encoding="utf-8",
            )
            expected = root / "expected.tsv"
            expected.write_bytes(b"existing\n")
            result = append_stop_times(source, expected)
            self.assertEqual(result, {"rows": 3, "already_ordered": False,
                                      "times_at_or_after_midnight": [1, 2], "missing_times": [1, 0]})
            self.assertEqual(expected.read_bytes(),
                             b"existing\nstop\tA\t2\tA\t0\t0\n"
                             b"stop\tA\t10\tB\t86400\t86459\n"
                             b"stop\tZ\t1\tC\t\t90062\n")

    def test_stop_time_rejects_calendar_units_and_out_of_range_elapsed_values(self):
        whole_seconds = (2**63 - 1) // 1_000_000
        self.assertEqual(seconds("2562047788:00:54"), whole_seconds)
        for value in ("1 day", "-1:00:00", "26:60:00", "26:00:60", "26:00:01.5", "2562047788:00:55"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                seconds(value)
