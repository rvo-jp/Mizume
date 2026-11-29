"""Verify unsigned decimal boundaries and exact report lines in native JSONL totals."""

from pathlib import Path
from shutil import copyfile
from subprocess import run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import ROOT, call, observe_stop_before_eof, regression_binary

COMPONENT = ROOT / "apps/jsonl-sum/sum.component.json"
LIBRARIES = tuple(ROOT / "stdlib" / name for name in (
    "text.spg.json", "io.spg.json", "numeric.spg.json",
))


class JsonlSumTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.root = Path(temporary.name).resolve()
        for source in [COMPONENT, *LIBRARIES]:
            copyfile(source, cls.root / source.name)
        cls.compiler = regression_binary()
        reply, result = call(cls.compiler, cls.root / "sum.spg.json", "deliver", dict(
            revision=0, output="jsonl-sum",
            edits=[dict(op="assemble_component", component=COMPONENT.name)]))
        if reply["isError"]:
            raise ValueError(result)
        cls.native_cases = len(result["verified_requirements"])
        cls.program = cls.root / "jsonl-sum"

    def test_retained_integer_cases_and_native_unsigned_totals(self):
        self.assertEqual(self.native_cases, 19)
        report, results = call(self.compiler, self.root / "numeric.spg.json", "verify",
                               dict(strict=True))
        self.assertFalse(report["isError"], results)
        observations = [row["actual"] for row in results["function_checks"]]
        for shape in ("record", "sum"):
            self.assertEqual(sum(shape in value for value in observations), 16)
        path = self.root / "values"
        prefix = b'{"count":14,"ignored":{"count":9}}\r\n{"other":25}\r\n{"c\\u006funt":6}\r\n'
        last = 2**64 - 1 - 40_000 * 20
        data = prefix * 40_000 + f'{{"count":{last}}}'.encode()
        path.write_bytes(data)
        result = run([self.program, path, "count"], capture_output=True, timeout=10)
        expected = b'{"sum":18446744073709551615,"numbers":80001,"rows":120001}\n'
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, expected, b""))
        self.assertEqual(path.read_bytes(), data)

    def test_first_row_error_discards_the_partial_total_after_multiple_windows(self):
        source = self.root / "too-large"
        prefix = b'{"count":1,"object":{"long":"' + b"a" * 155_000 + b'"}}\n'
        terminal = b'{"count":18446744073709551615}\n' + b" " * 1_100_000
        source.write_bytes(prefix + terminal)
        result = run([self.program, source, "count"], capture_output=True, timeout=10)
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (65, b"", b'{"error":"sum_overflow","line":2}\n'))

    def test_invalid_utf8_key_is_refused_before_file_access(self):
        path = self.root / "absent"
        result = run([self.program, path, b"\xff"], capture_output=True, timeout=10)
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (64, b"", b'{"error":"invalid_key_utf8","line":null}\n'))

    def test_a_piped_overflow_stops_before_eof_without_a_partial_total(self):
        observed = observe_stop_before_eof(
            [self.program, "-", "value"], b'{"value":18446744073709551615}\n{"value":1}\n',
        )
        self.assertEqual((observed.returncode, observed.stdout, observed.stderr),
                         (65, b"", b'{"error":"sum_overflow","line":2}\n'))
