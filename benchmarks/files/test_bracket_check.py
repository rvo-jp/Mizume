"""Use an independent stack for byte positions, nesting limits and stream behavior."""
import json
from pathlib import Path
from random import Random
from shutil import copyfile
from subprocess import run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import ROOT, call, regression_binary

CLOSING = {40: 41, 91: 93, 123: 125}
NAMES = {41: "round", 93: "square", 125: "curly"}


def inspect(row):
    openers = []
    for i, byte in enumerate(row):
        if byte in CLOSING:
            if len(openers) == 64:
                return "nesting_limit", i, None, None
            openers.append((i, CLOSING[byte]))
        elif byte in NAMES:
            if not openers:
                return "unexpected_close", i, None, None
            start, expected = openers.pop()
            if byte != expected:
                return "mismatched_close", i, start, NAMES[expected]
    if openers:
        start, expected = openers[-1]
        return "unclosed", len(row), start, NAMES[expected]
    return None


class BracketCheckTests(unittest.TestCase):
    def test_checks_nominal_frame_positions_and_stops_after_the_first_error(self):
        with TemporaryDirectory() as temporary:
            work = Path(temporary).resolve()
            assets = (ROOT/"apps/bracket-check/checker.component.json",
                      ROOT/"stdlib/text.spg.json", ROOT/"stdlib/io.spg.json")
            for asset in assets:
                copyfile(asset, work/asset.name)
            compiler = regression_binary()
            reply, checked = call(compiler, work/"brackets.spg.json", "deliver",
                                  dict(revision=0, output="bracket-check", edits=[
                                      dict(op="assemble_component", component="checker.component.json")]))
            self.assertFalse(reply["isError"], checked)
            self.assertEqual(len(checked["verified_requirements"]), 9)
            reply, library = call(compiler, work/"text.spg.json", "verify", dict(strict=True))
            self.assertFalse(reply["isError"], library)
            nodes = json.loads((work/"text.spg.json").read_bytes())["nodes"]
            function, = [int(id) for id, node in nodes.items()
                         if node["kind"] == "function" and node["name"] == "check_brackets"]
            examples = {int(id) for id, node in nodes.items() if node["kind"] == "requirement"
                        and node["targets"] == [function]}
            self.assertEqual(len(examples), 7)
            self.assertLessEqual(examples, {row["requirement"] for row in library["function_checks"]
                                            if row["passed"]})

            random = Random(20261130)
            rows = [b"[" + b"anything" * 24_001 + b"}",
                    b"(" * 64 + b")" * 64, b"(" * 65, b"foo", b"{{[]}}",
                    b"      " + b"(" * 64 + b")" * 63]
            for length in range(48):
                rows.append(bytes(random.choice(b"()[]{}ab\0\xff") for _ in range(length)))
            for data in rows:
                expected = inspect(data)
                input_bytes = b"prefix\n" + data + b"\n"
                if expected is not None:
                    input_bytes += b"!" * ((1 << 20) + 1)
                outcome = run([work/"bracket-check", "-"], cwd=work, input=input_bytes,
                              capture_output=True, timeout=12)
                if expected is None:
                    self.assertEqual((outcome.returncode, outcome.stdout, outcome.stderr),
                                     (0, b'{"lines":2,"error":null}\n', b""))
                else:
                    reason, position, start, closer = expected
                    self.assertEqual((outcome.returncode, outcome.stdout), (65, b""))
                    self.assertEqual(json.loads(outcome.stderr), dict(
                        error=reason, line=2, byte=position, opening_byte=start, expected=closer))
