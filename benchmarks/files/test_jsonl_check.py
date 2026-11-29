"""Verify the native JSON Lines tool against an independent parser."""
import json
from pathlib import Path
from random import Random
from shutil import copyfile
from subprocess import PIPE, Popen, run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import ROOT, call, regression_binary

COMPONENT = ROOT / "apps/jsonl-check/checker.component.json"
LIBRARIES = [ROOT / "stdlib/text.spg.json", ROOT / "stdlib/io.spg.json"]


def reject_constant(name):
    raise ValueError(name)


def expected(data):
    lines = data.split(b"\n")
    if lines[-1] == b"":
        lines.pop()
    for number, line in enumerate(lines, 1):
        try:
            text = line.decode("utf-8")
        except UnicodeDecodeError:
            return dict(records=number-1, error="invalid_utf8", line=number)
        try:
            json.loads(text, parse_constant=reject_constant)
        except ValueError:
            return dict(records=number-1, error="invalid_json", line=number)
    return dict(records=len(lines), error=None, line=None)


class JsonlCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        compiler = regression_binary()
        temporary = TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.root = Path(temporary.name).resolve()
        for source in [COMPONENT, *LIBRARIES]:
            copyfile(source, cls.root / source.name)
        reply, evidence = call(compiler, cls.root / "jsonl.spg.json", "deliver", dict(
            revision=0, output="jsonl-check",
            edits=[dict(op="assemble_component", component=COMPONENT.name)]))
        if reply["isError"]:
            raise ValueError(evidence)
        cls.native_cases = evidence["verified_requirements"]
        cls.executable = cls.root / "jsonl-check"

    def check_report(self, data, report=None):
        report = expected(data) if report is None else report
        path = self.root / "input"
        path.write_bytes(data)
        result = run([self.executable, path], capture_output=True, timeout=10)
        error = report["error"] is not None
        self.assertEqual(result.returncode, 65 if error else 0, (data[:100], result))
        self.assertEqual(result.stdout if error else result.stderr, b"")
        self.assertEqual(json.loads(result.stderr if error else result.stdout), report)
        self.assertEqual(path.read_bytes(), data)

    def test_grammar_matches_independent_predictions(self):
        self.assertEqual(len(self.native_cases), 13)
        cases = (
            b"", b"\n", b"\r\n", b"true\nfalse\nnull", b"1e350\r\n-0.244e-17",
            b'{"name":"escape:\\n","items":[{},[],0,1]}', b'{"a":1,"a":2}',
            b'""\n"\\u70b9"\n"\\ud800"', b"1.", b".1", b"+0.0", b"00", b"1e-", b"-", b"NaN",
            b'{"x" 4}', b'{x: 4}', b'{"x":}', b"[1,]", b"[[],{},", b"true,false",
            b'"\\u000"', b'"\\q"', b'"\x00"', b'"\xed\xa0\x80"', b'\xef\xbb\xbf{}',
        )
        for datum in cases:
            self.check_report(datum)
        random = Random(275)

        def value(depth):
            primitive = [None, 4.718, -270, False, "海🌍\\\"\n\r\x00"]
            if depth == 0:
                return random.choice(primitive)
            if random.random() < .35:
                return [value(depth-1) for _ in range(random.randrange(5))]
            if random.random() < .6:
                return {str(index):value(depth-1) for index in range(random.randrange(5))}
            return random.choice(primitive)

        records = [json.dumps(value(5), ensure_ascii=False).encode() for _ in range(80)]
        self.check_report(b"\r\n".join(records))
        for datum in records:
            position = random.randrange(len(datum))
            corrupted = datum[:position] + bytes([random.choice(b"0123-,]}u?\xff")]) + datum[position+1:]
            self.check_report(b"null\n"+corrupted+b"\ntrue")

    def test_bounds_and_read_windows_are_checked_in_the_native_binary(self):
        permitted = b"["*64+b"true"+b"]"*64
        self.check_report(permitted)
        self.check_report(b"["+permitted+b"]", dict(records=0,error="nesting_limit",line=1))
        record = b" "*(1024*1024-4)+b"null"
        self.check_report(record+b"\n")
        self.check_report(record+b" \n", dict(records=0,error="read_limit",line=None))
        # Force an object, a multibyte scalar and a final LF across different windows.
        self.check_report((b"null\n"*26213) + b' {"name":"'+ "東京".encode()+b'"}\r\ntrue')

    def test_piped_records_cross_reading_windows_and_keep_the_file_diagnostic(self):
        data = b"null\n" * 26214 + b'{"key":"' + "世界🌍".encode() + b'"}'
        for contents in (data, data + b'\n{"bad":0,}'):
            report = expected(contents)
            observed = run([self.executable, "-"], input=contents, capture_output=True, timeout=10)
            error = report["error"] is not None
            self.assertEqual(observed.returncode, 65 if error else 0)
            self.assertEqual(observed.stdout if error else observed.stderr, b"")
            self.assertEqual(json.loads(observed.stderr if error else observed.stdout), report)

    def test_rejects_a_complete_invalid_line_while_the_pipe_stays_open(self):
        with Popen([self.executable, "-"], stdin=PIPE, stdout=PIPE, stderr=PIPE) as observed:
            try:
                observed.stdin.write(b"null\n{bad}\n")
                observed.stdin.flush()
                self.assertEqual(observed.wait(timeout=5), 65)
            finally:
                if observed.poll() is None:
                    observed.kill()
                observed.stdin.close()
                observed.stdin = None
            stdout, stderr = observed.communicate(timeout=5)
        self.assertEqual(stdout, b"")
        self.assertEqual(json.loads(stderr), dict(records=1, error="invalid_json", line=2))

    def test_special_string_bytes_at_native_block_boundaries(self):
        for position in (14, 15, 16, 17, 31, 32, 63, 65535, 131071):
            prefix = b'"' + b"x" * position
            self.check_report(prefix + b'\\"continued"')
            self.check_report(prefix + b'\x00continued"')
            self.check_report(prefix + b'\x80continued"')
