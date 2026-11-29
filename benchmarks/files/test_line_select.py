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

            graph = root / "filter.spg.json"
            before = graph.read_bytes()
            nodes = json.loads(before)["nodes"]
            fold_id, fold = next((int(id), node) for id, node in nodes.items()
                                 if node["kind"] == "fold_file")
            counts = fold["output"]["line_counts"]
            duplicate = fold["output"] | {"line_counts": counts | {"skipped": counts["kept"]}}
            reply, refused = call(regression_binary(), graph, "apply", dict(revision=1, edits=[
                dict(op="replace", id=fold_id, node=fold | {"output": duplicate})]))
            self.assertTrue(reply["isError"], refused)
            self.assertIn("invalid_line_counts", {item["code"] for item in refused["diagnostics"]})
            self.assertEqual(graph.read_bytes(), before)

            edits = [dict(op="replace", id=nodes[str(binding)]["value"],
                          node=dict(kind="size", value=value))
                     for binding, value in ((counts["kept"], 11), (counts["skipped"], 22))]
            reply, report = call(regression_binary(), graph, "apply", dict(revision=1, edits=edits))
            self.assertFalse(reply["isError"], report)
            reply, artifact = call(regression_binary(), graph, "build", dict(output="observe-counts"))
            self.assertFalse(reply["isError"], artifact)
            source.write_bytes(b"a\n" * 80_000 + b"a" * 1_048_577)
            output.write_bytes(b"earlier")
            failed = run([root / "observe-counts", source, output, "a"], capture_output=True, timeout=10)
            self.assertEqual((failed.returncode, failed.stdout), (65, b""))
            self.assertEqual(json.loads(failed.stderr), dict(matched=11, skipped=22, error="limit_reached"))
            self.assertEqual(output.read_bytes(), b"earlier")
