"""Exercise the calendar component on inputs beyond its saved release examples."""

from datetime import date
from itertools import permutations
import json
import os
from pathlib import Path
from subprocess import PIPE, run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.files.components import publish_component
from benchmarks.support import ROOT, call, observe_stop_before_eof, regression_binary

COMPONENT = ROOT / "apps/gtfs-calendar-check/calendar.component.json"
HEADER = b"service_id,date,exception_type\n"


class GtfsCalendarCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        root = Path(directory.name)
        cls.graph = root / "calendar.spg.json"
        cls.compiler = regression_binary()
        publish_component(cls.compiler, cls.graph, COMPONENT)
        cls.program = root / COMPONENT.parent.name

    def stdin(self, data):
        result = run([self.program, "-"], input=data, capture_output=True, timeout=12)
        return result.returncode, result.stdout, result.stderr

    def test_calendar_dates_follow_gregorian_leap_years_and_month_bounds(self):
        for year, month, day in [
            (1, 1, 1), (4, 2, 29), (100, 2, 29), (400, 2, 29), (1900, 2, 29),
            (2000, 2, 29), (2024, 2, 29), (2026, 4, 31), (2026, 0, 1),
            (2026, 13, 1), (2026, 1, 0), (2026, 1, 32), (9999, 12, 31), (0, 1, 1),
        ]:
            try:
                date(year, month, day)
                valid = True
            except ValueError:
                valid = False
            with self.subTest(year=year, month=month, day=day):
                raw = HEADER + f"s,{year:04d}{month:02d}{day:02d},1\n".encode()
                expected = ((0, b'{"records":1,"error":null}\n', b"") if valid else
                            (65, b"", b'{"error":"invalid_date","record":2}\n'))
                self.assertEqual(self.stdin(raw), expected)

    def test_column_order_and_record_boundaries_do_not_change_validation(self):
        labels = HEADER.strip().split(b",")
        fields = ['"東京,""中央"""'.encode(), b'"20240229"', b'"2"']
        for order in permutations(range(3)):
            header = b",".join(labels[i] for i in order)
            row = b",".join(fields[i] for i in order)
            with self.subTest(order=order):
                records = b"\xef\xbb\xbf" + header + b"\r\n" + row + b"\r\n" + row
                self.assertEqual(self.stdin(records), (0, b'{"records":2,"error":null}\n', b""))

    def test_limited_records_can_span_multiple_read_windows(self):
        for size, status, expected in [
            (512 * 1024, 0, b'{"records":1,"error":null}\n'),
            (1024 * 1024, 65, b'{"error":"read_limit","record":null}\n'),
        ]:
            with self.subTest(size=size):
                result = self.stdin(HEADER + b"x" * size + b",20240101,1\r\n")
                self.assertEqual(result, (status, b"", expected) if status else (0, expected, b""))

    def test_first_complete_invalid_record_stops_without_waiting_for_eof(self):
        result = observe_stop_before_eof([self.program, "-"], HEADER + b"s,20240230,1\n")
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (65, b"", b'{"error":"invalid_date","record":2}\n'))

    def test_verified_output_waits_for_the_end_of_input(self):
        row = b"evening,20240229,1\r\n"
        repeated = HEADER + row * 30_000
        for data, status, expected in [
            (repeated + b"night,20240301,2", 0, b""),
            (repeated + b"night,20240230,2", 65, b'{"error":"invalid_date","record":30002}\n'),
        ]:
            with self.subTest(status=status):
                result = run([self.program, "--emit", "csv", "-"], input=data, capture_output=True, timeout=12)
                self.assertEqual(result.returncode, status)
                self.assertEqual(result.stderr, expected)
                self.assertEqual(result.stdout, b"" if status else data)

    def test_verified_output_reports_a_closed_pipe(self):
        for mode in ("csv", "standard"):
            for day, status, diagnostic in [
                (29, 74, b'{"error":"io_failed","record":null}\n'),
                (30, 65, b'{"error":"invalid_date","record":2}\n'),
            ]:
                with self.subTest(mode=mode, day=day):
                    reader, writer = os.pipe()
                    os.close(reader)
                    try:
                        result = run([self.program, "--emit", mode, "-"],
                                     input=HEADER + f"s,202402{day},1\n".encode(),
                                     stdout=writer, stderr=PIPE, timeout=12)
                    finally:
                        os.close(writer)
                    self.assertEqual((result.returncode, result.stderr), (status, diagnostic))

    def test_projection_checks_discarded_columns_across_windows(self):
        header = b"holiday_name,exception_type,service_id,date\r\n"
        note = b'"Winter\n' + b"x" * 150_000 + b' ""service"""'
        tail = b',1,"North ""Express""",20240229\r\n'
        argv = [self.program, "--emit", "standard", "-"]
        accepted = run(argv, input=header + note + tail, capture_output=True, timeout=12)
        self.assertEqual((accepted.returncode, accepted.stdout, accepted.stderr),
                         (0, HEADER + b'"North ""Express""",20240229,1\n', b""))
        rejected = run(argv, input=header + note + tail + b'\xff,1,s,20240229\n',
                       capture_output=True, timeout=12)
        self.assertEqual((rejected.returncode, rejected.stdout, rejected.stderr),
                         (65, b"", b'{"error":"invalid_utf8","record":3}\n'))

    def test_projection_keeps_a_bom_character_inside_a_data_value(self):
        process = run(
            [self.program, "--emit", "standard", "-"],
            input=b"\xef\xbb\xbfservice_id,date,exception_type,holiday_name\r\n"
                  b"\xef\xbb\xbfNorth,20240229,1,Winter\r\n",
            capture_output=True, timeout=12,
        )
        self.assertEqual((process.returncode, process.stdout, process.stderr),
                         (0, HEADER + b"\xef\xbb\xbfNorth,20240229,1\n", b""))

    def test_file_fold_requires_one_explicit_output_destination(self):
        original = self.graph.read_bytes()
        snapshot = json.loads(original)
        fold, operation = next(
            (int(key), value) for key, value in snapshot["nodes"].items()
            if value.get("output", {}).get("stdout") is True
        )
        output = operation["output"]
        source = snapshot["nodes"][str(operation["path"])]
        path = snapshot["next_id"]
        for edits in [
            [dict(op="replace", id=fold, node=dict(operation, output=dict(output, stdout=False)))],
            [dict(op="insert", node=source),
             dict(op="replace", id=fold, node=dict(operation, output=dict(output, path=path)))],
        ]:
            reply, details = call(self.compiler, self.graph, "apply",
                                  dict(revision=snapshot["revision"], edits=edits))
            self.assertTrue(reply["isError"], details)
            self.assertIn("invalid_fold_destination", [item["code"] for item in details["diagnostics"]])
            self.assertEqual(self.graph.read_bytes(), original)
