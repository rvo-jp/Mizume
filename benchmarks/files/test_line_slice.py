"""Check native positional parsing, file selection, and failure ordering."""
import json
from pathlib import Path
from random import Random
from shutil import copyfile
from subprocess import run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import ROOT, call, regression_binary


class LineSliceTests(unittest.TestCase):
    def test_native_slice_preserves_windows_and_rejects_late_input_errors(self):
        with TemporaryDirectory() as temporary:
            work = Path(temporary).resolve()
            for name in ("apps/line-slice/slice.component.json",
                         "stdlib/numeric.spg.json", "stdlib/io.spg.json"):
                source = ROOT/name
                copyfile(source, work/source.name)
            reply, evidence = call(regression_binary(),work/"slice.spg.json","deliver",dict(
                revision=0,output="line-slice",edits=[dict(op="assemble_component",component="slice.component.json")]))
            self.assertFalse(reply["isError"],evidence)
            self.assertEqual(len(evidence["verified_requirements"]),12)

            random = Random(20261130)
            rows = [b"first", b"", b"A" * 140_001] + [
                random.randbytes(random.randrange(70)).replace(b"\n",b"\0") for _ in range(16_001)]
            rows.append(b"last\r")
            records = [row+b"\n" for row in rows[:-1]] + [rows[-1]]
            content = b"".join(records)
            program = work/"line-slice"
            for start,count in ((0,3),(2,1),(7,500),(16_000,999),(0,0),(2**64-1,10),(1,2**64-1)):
                result = run([program,"-","-",str(start),str(count)], cwd=work,input=content,
                             capture_output=True,timeout=15)
                expected = b"".join(records[start:start+count])
                self.assertEqual((result.returncode,result.stdout,result.stderr),(0,expected,b""))
            failed = run([program,"-","-","0","1"],cwd=work,input=content+b"\n"+b"x"*((1<<20)+1),
                         capture_output=True,timeout=15)
            self.assertEqual((failed.returncode,failed.stdout,failed.stderr),
                             (65,b"",b'{"error":"limit_reached"}\n'))
