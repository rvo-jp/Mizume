"""Check command-line byte arguments that a JSON fixture cannot supply."""
import json
from pathlib import Path
from shutil import copyfile
from subprocess import run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import ROOT, call, regression_binary

COMPONENT = ROOT / "apps/line-select/select.component.json"
IO = ROOT / "stdlib/io.spg.json"


class LineSelectTests(unittest.TestCase):
    def test_capture_raw_argument_bytes_and_match_only_within_one_line(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            for path in (COMPONENT, IO):
                copyfile(path, root / path.name)
            reply, evidence = call(regression_binary(), root / "filter.spg.json", "deliver", dict(
                revision=0, output="line-select",
                edits=[dict(op="assemble_component", component=COMPONENT.name)]))
            self.assertFalse(reply["isError"], evidence)
            self.assertEqual(len(evidence["verified_requirements"]), 10)

            source = root / "incoming"
            output = root / "filtered"
            matching = b"\xff\x00\r\n"
            source.write_bytes(b"\n" + b"a" * 131_068 + b"\n" + matching + b"\xff")
            for pattern, wanted, count in (
                (b"\xff", matching + b"\xff", 2),
                (b"/a", b"", 0),
                (b"\xff\n", b"", 0),
            ):
                result = run([root / "line-select", source, output, pattern], capture_output=True, timeout=10)
                self.assertEqual((result.returncode, result.stderr), (0, b""))
                self.assertEqual(json.loads(result.stdout), dict(matched=count, skipped=4-count, error=None))
                self.assertEqual(output.read_bytes(), wanted)
