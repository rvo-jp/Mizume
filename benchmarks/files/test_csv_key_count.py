"""Grade the published CSV groups with an independent reader."""

from collections import Counter
import csv
from io import StringIO
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.files.components import publish_component
from benchmarks.support import ROOT, regression_binary


class CsvKeyCountTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.root = Path(directory.name).resolve()
        cls.program = cls.root / "csv-key-count"
        publish_component(regression_binary(), cls.root / "count.spg.json",
                          ROOT / "apps/csv-key-count/count.component.json")

    def test_independent_values_and_counts_across_a_quoted_read_window(self):
        keys = ("a", "", '"abc"', "b, c", "x\ty", "x\r\ny", "地下鉄", "é", 'a"' * 50_000)
        source = StringIO(newline="")
        writer = csv.writer(source)
        writer.writerow(("another", 'the "key"', "tail"))
        data = [keys[(index * 7) % len(keys)] for index in range(205)]
        for index, value in enumerate(data):
            writer.writerow((index, value, "ignored"))
        input_file = self.root / "input.csv"
        input_file.write_bytes(source.getvalue().encode("utf-8"))
        output = self.root / "counts.csv"
        result = run([self.program, input_file, output, 'the "key"'], capture_output=True, timeout=12)
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (0, b'{"counted":205}\n', b""))
        with output.open(encoding="utf-8", newline="") as file:
            actual = [(value, int(count)) for value, count in csv.reader(file, strict=True)]
        self.assertEqual(actual, sorted(Counter(data).items()))

    def test_distinct_key_limit_preserves_a_previously_published_file(self):
        output = self.root / "bounded.csv"
        output.write_bytes(b"previous result")
        keys = ("key\n" + "".join(f"k{n:05d}\n" for n in range(8193))).encode()
        result = run([self.program, "-", output, "key"], input=keys, capture_output=True, timeout=12)
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (65, b"", b'{"error":"limit_reached","record":null}\n'))
        self.assertEqual(output.read_bytes(), b"previous result")
