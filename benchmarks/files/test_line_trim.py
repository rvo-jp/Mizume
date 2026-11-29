"""Verify a library-selected subview through the real bounded native pipeline."""
import json
from pathlib import Path
from random import Random
from shutil import copyfile
from subprocess import run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import GraphEdits, ROOT, call, regression_binary

COMPONENT = ROOT / "apps/line-trim/trim.component.json"
LIBRARIES = [ROOT / "stdlib" / name for name in ("text.spg.json", "io.spg.json")]


class LineTrimTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.compiler = regression_binary()
        temporary = TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.root = Path(temporary.name).resolve()
        cls.graph = cls.root / "trim.spg.json"
        for source in (COMPONENT, *LIBRARIES):
            copyfile(source, cls.root / source.name)
        reply, evidence = call(cls.compiler, cls.graph, "deliver", dict(
            revision=0, output="line-trim",
            edits=[dict(op="assemble_component", component=COMPONENT.name)]))
        if reply["isError"]:
            raise ValueError(evidence)
        cls.saved_cases = evidence["verified_requirements"]
        cls.executable = cls.root / "line-trim"

    def test_projection_matches_independent_oracle_across_windows(self):
        self.assertEqual(len(self.saved_cases), 10)
        random = Random(20261130)
        rows = [b"\t" * (1 << 20), b" " * 131072 + b"x\0\xff\r" + b"\t" * 131075]
        for _ in range(7000):
            left = random.choice((b"", b" ", b"\t", b" \t"))
            right = random.choice((b"", b" ", b"\t", b" \t"))
            content = random.randbytes(random.randrange(16)).replace(b"\n", b"\x00")
            rows.append(left + content + right)
        rows.append(b" \tunterminated\t  ")
        data = b"\n".join(rows)
        expected = b"\n".join(row.strip(b" \t") for row in rows)
        received = run([self.executable, "-", "-"], cwd=self.root, input=data,
                       capture_output=True, timeout=12)
        self.assertEqual((received.returncode, received.stdout, received.stderr),
                         (0, expected, b""))

    def test_predicate_with_many_disjoint_ranges_preserves_internal_bytes(self):
        graph = self.root / "odd-boundaries.spg.json"
        copyfile(self.graph, graph)
        snapshot = json.loads(graph.read_bytes())
        model, = [node for node in snapshot["nodes"].values() if node["kind"] == "view_trim_where"]
        e = GraphEdits(snapshot["revision"],snapshot["next_id"])
        byte = model["byte"]
        toggled = e.binary("bit_xor",e.read(byte),e.integer(1))
        old = model["predicate"]
        argument, = snapshot["nodes"][str(old)]["args"]
        # Every odd byte forms a separate range, so the runtime evaluates this predicate.
        edits = [*e.requests[1:],dict(op="remove",id=argument),
                 dict(op="replace",id=old,node=dict(kind="binary",op="less_than",left=toggled,right=e.next_id)),
                 dict(op="insert",node=dict(kind="read",binding=byte))]
        reply, staged = call(self.compiler,graph,"apply",dict(revision=snapshot["revision"],edits=edits))
        self.assertFalse(reply["isError"],staged)
        reply, built = call(self.compiler,graph,"build",dict(output="odd-boundaries"))
        self.assertFalse(reply["isError"],built)
        data = b"\x02A\x00C\x02\nBB\n\x00A\x02"
        result = run([self.root / "odd-boundaries","-","-"],input=data,capture_output=True,timeout=12)
        self.assertEqual((result.returncode,result.stdout,result.stderr),(0,b"A\x00C\n\nA",b""))

    def test_pipe_with_late_oversize_row_publishes_nothing(self):
        data = b"x\n" * 180_000 + b"\t" * ((1 << 20) + 1)
        received = run([self.executable, "-", "-"], cwd=self.root, input=data,
                       capture_output=True, timeout=12)
        self.assertEqual((received.returncode, received.stdout, received.stderr),
                         (65, b"", b'{"error":"limit_reached"}\n'))

    def test_line_output_rejects_an_unrelated_view_and_an_additional_range(self):
        graph = self.root / "checked.spg.json"
        copyfile(self.graph, graph)
        baseline = graph.read_bytes()
        snapshot = json.loads(baseline)
        nodes = snapshot["nodes"]
        (fold, original), = [(int(id), node) for id, node in nodes.items() if node["kind"] == "fold_file"]
        out = original["output"]
        selected = out["line_view"]
        (argument,) = nodes[str(selected)]["args"]
        next_id = snapshot["next_id"]

        e = GraphEdits(snapshot["revision"], next_id)
        a = e.node("parameter", name="extra", ty="byte_view")
        capture = e.node("parameter", name="captured", ty="byte_view")
        entry = nodes[str(snapshot["entry"])]
        unrelated = [
            *e.requests[1:],
            dict(op="replace", id=snapshot["entry"], node=entry | {"params": [*entry["params"], a]}),
            dict(op="replace", id=argument, node=dict(kind="read", binding=capture)),
            dict(op="replace", id=fold, node=original | {
                "line": original["line"] | {"captures": [dict(binding=capture, **{"from": a})]}}),
        ]

        e = GraphEdits(snapshot["revision"], next_id)
        interval = dict(start=e.node("size", value=0), end=e.node("size", value=1))
        ambiguous = [*e.requests[1:], dict(op="replace", id=fold, node=original | {
            "output": out | {"line_range": interval}})]

        for code, edits in (("invalid_line_view_origin", unrelated), ("invalid_line_view", ambiguous)):
            with self.subTest(code=code):
                reply, rejected = call(self.compiler, graph, "apply", dict(
                    revision=snapshot["revision"], edits=edits))
                self.assertTrue(reply["isError"], rejected)
                self.assertIn(code, {diag["code"] for diag in rejected["diagnostics"]})
                self.assertEqual(graph.read_bytes(), baseline)
