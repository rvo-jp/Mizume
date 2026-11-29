"""Verify merged output and the previous row's borrowed bytes through native runs."""
import json
from pathlib import Path
from random import Random
from shutil import copyfile
from subprocess import run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import ROOT, call, observe_stop_before_eof, regression_binary

COMPONENT = ROOT / "apps/merge-lines/merge.component.json"
IO = ROOT / "stdlib/io.spg.json"


class MergeLinesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = TemporaryDirectory()
        cls.addClassCleanup(work.cleanup)
        cls.root = Path(work.name).resolve()
        cls.compiler = regression_binary()
        for path in (COMPONENT, IO):
            copyfile(path, cls.root / path.name)
        cls.executable = cls.root / "merge-lines"
        reply, evidence = call(cls.compiler, cls.root / "merge.spg.json", "deliver", dict(
            revision=0, output=cls.executable.name,
            edits=[dict(op="assemble_component", component=COMPONENT.name)]))
        if reply["isError"]:
            raise ValueError(evidence)
        cls.checked = len(evidence["verified_requirements"])

    def merge(self, left, right, destination):
        result = run([self.executable, left, right, destination], capture_output=True, timeout=15)
        self.assertFalse(list(self.root.glob(".mizume-output.*")))
        return result

    def test_matches_binary_sort_with_duplicates_and_a_held_long_row(self):
        self.assertEqual(self.checked, 17)
        rng = Random(763)
        pool = [bytes(rng.choice(b"abcd\0\r\x80\xff") for _ in range(rng.randrange(1, 80)))
                for _ in range(10_000)]
        x = sorted(pool[::7] + [b"y"*77_511, b"\xff"*120_021, b"\xffz", b""])
        y = sorted(pool[1::2] + [b"\x80"*140_050, b"y"*77_511, b"\xffz", b""])
        left, right, output = (self.root / name for name in ("left.sorted", "right.sorted", "merged"))
        # Left has no terminal delimiter. Right uses LF for every record.
        left.write_bytes(b"\n".join(x))
        right.write_bytes(b"".join(row+b"\n" for row in y))
        merged = self.merge(left, right, output)
        self.assertEqual((merged.returncode, merged.stderr), (0, b""))
        self.assertEqual(json.loads(merged.stdout), dict(rows=len(x) + len(y)))
        self.assertEqual(output.read_bytes(), b"".join(row+b"\n" for row in sorted([*x, *y])))

    def test_previous_row_keeps_its_original_bytes_when_reusing_a_window_or_pending_buffer(self):
        left, right, output = (self.root / name for name in ("unordered", "sibling", "protected"))
        output.write_bytes(b"approved version")
        for length, side in ((32767, "left"), (90001, "right"), (32768, "right")):
            with self.subTest(length=length, side=side):
                data = b"z"*length+b"\n"+b"b"*length+b"\n"
                left.write_bytes(data if side == "left" else b"a\n")
                right.write_bytes(data if side == "right" else b"a\n")
                result = self.merge(left, right, output)
                self.assertEqual((result.returncode, result.stdout), (65, b""))
                self.assertEqual(json.loads(result.stderr), dict(error=f"{side}_unsorted", line=2))
                self.assertEqual(output.read_bytes(), b"approved version")

    def test_detects_a_late_regression_after_writing_multiple_output_windows(self):
        left, right, output = (self.root / name for name in ("late", "previously_sorted", "existing"))
        prefix = [f"{n:06d},{'a' * 30}".encode() for n in range(20_000)]
        left.write_bytes(b"\n".join(prefix)+b"\n000001,regression")
        right.write_bytes(b"000002,already\n")
        output.write_bytes(b"before")
        result = self.merge(left, right, output)
        self.assertEqual((result.returncode, result.stdout), (65, b""))
        self.assertEqual(json.loads(result.stderr), dict(error="left_unsorted", line=len(prefix)+1))
        self.assertEqual(output.read_bytes(), b"before")

    def test_open_pipe_is_rejected_without_releasing_spooled_rows(self):
        right = self.root / "pipe-right"
        right.write_bytes(b"b\n")
        result = observe_stop_before_eof([self.executable, "-", right, "-"], b"a\nz\nc\n")
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (65, b"", b'{"error":"left_unsorted","line":3}\n'))
        self.assertFalse(list(self.root.glob(".mizume-output.*")))
