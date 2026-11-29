"""Compare native named-column masking with a separate CSV parser."""

import csv
from io import StringIO
from pathlib import Path
from random import Random
from shutil import copyfile
from subprocess import run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import ROOT, call, regression_binary

COMPONENT = ROOT / "apps/csv-redact/redact.component.json"
LIBRARIES = (ROOT / "stdlib/text.spg.json", ROOT / "stdlib/io.spg.json")


def encoded(rows):
    written = StringIO(newline="")
    writer = csv.writer(written, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    writer.writerows(rows)
    return written.getvalue()


class CsvRedactTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.root = Path(temporary.name).resolve()
        for source in [COMPONENT, *LIBRARIES]:
            copyfile(source, cls.root / source.name)
        response, evidence = call(regression_binary(), cls.root / "redact.spg.json", "deliver", dict(
            revision=0, output="csv-redact",
            edits=[dict(op="assemble_component", component=COMPONENT.name)]))
        if response["isError"]:
            raise ValueError(evidence)
        cls.conditions = len(evidence["verified_requirements"])
        cls.program = cls.root / "csv-redact"

    def invoke(self, source, output, field):
        response = run([self.program, source, output, field], capture_output=True, timeout=10)
        self.assertFalse(list(self.root.glob(".mizume-output.*")))
        return response

    def test_matches_an_independent_parser_across_windows_and_preserves_raw_framing(self):
        self.assertEqual(self.conditions, 22)
        random = Random(412)
        fragments = ["", "line\r\nbreak", "LF\nhere", "cr\rhere", '"quoted"', "東京", "a,b", " leading "]
        header = ["a" * 145_000, 'the "name"', "note"]
        rows = [[str(i), random.choice(fragments), random.choice(fragments)] for i in range(7_000)]
        rows.extend([
            ["large retained value", "masked", "b\r\n" * 54_000],
            ["large masked value", '""\r\n' * 42_000, "kept"],
        ])
        data = ("\ufeff" + encoded([header, *rows]).removesuffix("\r\n")).encode()
        expected_rows = [header, *([left, "", right] for left, _, right in rows)]
        expected = ("\ufeff" + encoded(expected_rows).removesuffix("\r\n")).encode()
        source, destination = self.root / "windowed", self.root / "masked"
        source.write_bytes(data)
        response = self.invoke(source, destination, header[1])
        self.assertEqual((response.returncode, response.stdout, response.stderr),
                         (0, b'{"masked":7002}\n', b""))
        self.assertEqual(destination.read_bytes(), expected)
        self.assertEqual(source.read_bytes(), data)
        parsed = csv.reader(StringIO(destination.read_bytes().decode("utf-8-sig"), newline=""), strict=True)
        previous_limit = csv.field_size_limit(1_048_576)
        try:
            self.assertEqual(list(parsed), expected_rows)
        finally:
            csv.field_size_limit(previous_limit)

        destination.write_bytes(b"prior destination")
        piped = run([self.program, "-", destination, header[1]], input=data, capture_output=True, timeout=10)
        self.assertEqual((piped.returncode, piped.stdout, piped.stderr),
                         (response.returncode, response.stdout, response.stderr))
        self.assertEqual(destination.read_bytes(), expected)

    def test_late_failure_counts_logical_records_and_keeps_the_old_file(self):
        source, destination = self.root / "invalid-late", self.root / "previous"
        data = b'head,name\r\n' + b'1,"a\r\nb"\r\n' * 27_000
        tail = b'2,c,extra'
        source.write_bytes(data + tail)
        destination.write_bytes(b"before")
        response = self.invoke(source, destination, "name")
        self.assertEqual((response.returncode, response.stdout, response.stderr),
                         (65, b"", b'{"error":"inconsistent_column_count","record":27002}\n'))
        self.assertEqual(source.read_bytes(), data + tail)
        self.assertEqual(destination.read_bytes(), b"before")

    def test_invalid_key_is_reported_before_the_input_is_opened(self):
        destination = self.root / "unchanged"
        destination.write_bytes(b"before")
        response = self.invoke(self.root / "absent", destination, b"\xff")
        self.assertEqual((response.returncode, response.stdout, response.stderr),
                         (64, b"", b'{"error":"invalid_key_utf8","record":null}\n'))
        self.assertEqual(destination.read_bytes(), b"before")
