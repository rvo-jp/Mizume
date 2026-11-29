"""Check adjacent de-duplication without copying borrowed rows into program state."""
import json
from pathlib import Path
from random import Random
from shutil import copyfile
from subprocess import run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import GraphEdits, ROOT, call, regression_binary

COMPONENT = ROOT / "apps/line-uniq/uniq.component.json"
DEPENDENCIES = [ROOT / "stdlib" / name for name in ("io.spg.json", "text.spg.json")]


def unique_rows(data, key=lambda row: row):
    output = bytearray()
    previous = None
    with_lf, separator, final = data.rpartition(b"\n")
    rows = with_lf.split(b"\n") if separator else ()
    for row in rows:
        current = key(row)
        if current != previous:
            output.extend(row + b"\n")
        previous = current
    if final and key(final) != previous:
        output.extend(final)
    return bytes(output)


class LineUniqTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.root = Path(directory.name).resolve()
        cls.compiler = regression_binary()
        for source in (COMPONENT, *DEPENDENCIES):
            copyfile(source, cls.root / source.name)
        cls.executable = cls.root / "line-uniq"
        reply, result = call(cls.compiler, cls.root / "uniq.spg.json", "deliver", dict(
            revision=0, output=cls.executable.name,
            edits=[dict(op="assemble_component", component=COMPONENT.name)]))
        if reply["isError"]:
            raise ValueError(result)
        cls.saved = len(result["verified_requirements"])

    def test_previous_row_remains_borrowed_at_window_edges_and_at_eof(self):
        self.assertEqual(self.saved, 14)
        rng = Random(61)
        rows = []
        for _ in range(120):
            row = bytes(rng.choice(b"ab\0\xff") for _ in range(rng.randrange(1, 900)))
            rows.extend([row] * rng.randrange(1, 8))
        long_row = b"z\0" * 95_001
        across = b"p" * (131_072 - 1)
        data = b"\n".join([across, across, long_row, long_row, *rows, b"", b"", long_row, long_row])
        path = self.root / "input"
        path.write_bytes(data)
        expected = unique_rows(data)
        direct = run([self.executable, path, "-"], capture_output=True, timeout=12)
        pipe = run([self.executable, "-", "-"], input=data, capture_output=True, timeout=12)
        for result in (direct, pipe):
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, expected, b""))
        late_error = data + b"\n" + b"x" * 1_048_577
        refused = run([self.executable, "-", "-"], input=late_error, capture_output=True, timeout=12)
        self.assertEqual((refused.returncode, refused.stdout, refused.stderr),
                         (65, b"", b'{"error":"limit_reached"}\n'))

    def test_trimmed_keys_preserve_original_bytes_across_long_rows(self):
        long = b"\0z\xff" * 71_011
        data = b"\n".join([b" \t"+long+b" ", long, b"\t"+long+b"\t", b" a\r", b"a", b"a "])
        for arguments, key in ((["--key","trimmed"], lambda row: row.strip(b" \t")),
                               ([], lambda row: row)):
            result = run([self.executable,*arguments,"-","-"],
                         input=data,capture_output=True,timeout=12)
            self.assertEqual((result.returncode,result.stdout,result.stderr),(0,unique_rows(data,key),b""))

    def test_ordinal_advances_for_rows_the_selection_drops(self):
        graph = self.root / "numbered.spg.json"
        copyfile(self.root / "uniq.spg.json", graph)
        saved = json.loads(graph.read_bytes())
        (fold, model), = [(int(node), value) for node,value in saved["nodes"].items()
                         if value["kind"] == "fold_file"]
        e = GraphEdits(saved["revision"], saved["next_id"])
        ordinal = e.node("parameter", name="number", ty="size")
        selected = [dict(kind="decimal", value=e.read(ordinal)), dict(kind="literal", bytes=[58]),
                    dict(kind="view", value=e.read(model["line"]["binding"]))]
        replacement = model | {"line":model["line"] | {"ordinal":ordinal},
                               "output":model["output"] | {"line_parts":selected}}
        reply, applied = call(self.compiler, graph, "apply", dict(revision=saved["revision"], edits=[
            *e.requests[1:],dict(op="replace",id=fold,node=replacement)]))
        self.assertFalse(reply["isError"], applied)
        reply, built = call(self.compiler, graph, "build", dict(output="numbered"))
        self.assertFalse(reply["isError"], built)
        data = b"\n\nx\nx\nlast"
        result = run([self.root / "numbered","-","-"], input=data, capture_output=True, timeout=12)
        self.assertEqual((result.returncode,result.stdout,result.stderr),(0,b"1:\n3:x\n5:last",b""))

    def test_previous_bindings_cannot_escape_the_row_scope(self):
        graph = self.root / "out-of-scope.spg.json"
        e = GraphEdits()
        path = e.node("parameter", name="input", ty="path")
        state = e.node("parameter", name="state", ty="bool")
        present = e.node("parameter", name="had_row", ty="bool")
        initial = e.node("bool", value=False)
        fold = e.node("fold_file", path=e.read(path), initial=initial, state=state,
                      line=dict(binding=e.node("parameter", name="row", ty="byte_view"), max_bytes=64,
                                previous=dict(binding=e.node("parameter", name="prior", ty="byte_view"),
                                              present=present)),
                      update=e.read(present), max_buffer_bytes=4)
        result = e.node("bool", value=True)
        e.node("function", name="observe_successive_rows", params=[path], returns="bool",
                          body=e.node("block", statements=[e.node("discard", value=fold)]), result=result)
        e.commit(self.compiler, graph)
        before = graph.read_bytes()
        original = json.loads(before)["nodes"][str(fold)]
        for field, value in (
            ("until", [dict(op="insert", node=dict(kind="read", binding=present)),
                       dict(op="replace", id=fold, node=original | {"until": e.next_id})]),
            ("escaping result", [dict(op="replace", id=result, node=dict(kind="read", binding=present))]),
        ):
            with self.subTest(field=field):
                reply, refused = call(self.compiler, graph, "apply", dict(revision=1, edits=value))
                self.assertTrue(reply["isError"], refused)
                self.assertIn("binding_out_of_scope", {d["code"] for d in refused["diagnostics"]})
                self.assertEqual(graph.read_bytes(), before)
