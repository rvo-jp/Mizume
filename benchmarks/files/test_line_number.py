"""Test typed line output through the real file and standard-stream entry."""
import json
from pathlib import Path
from random import Random
from shutil import copyfile
from subprocess import run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import GraphEdits, ROOT, call, regression_binary

COMPONENT = ROOT / "apps/line-number/number.component.json"


class LineNumberTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.compiler = regression_binary()
        temporary = TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.root = Path(temporary.name).resolve()
        cls.graph = cls.root / "number.spg.json"
        for source in (COMPONENT, ROOT / "stdlib/io.spg.json"):
            copyfile(source, cls.root / source.name)
        reply, evidence = call(cls.compiler, cls.graph, "deliver", dict(
            revision=0, output="line-number",
            edits=[dict(op="assemble_component", component=COMPONENT.name)]))
        if reply["isError"]:
            raise ValueError(evidence)
        cls.cases = evidence["verified_requirements"]
        cls.executable = cls.root / "line-number"

    def invoke(self, program, *argv, content=None):
        return run([program, *argv], cwd=self.root, input=content, capture_output=True, timeout=12)

    def test_matches_independent_numbering_for_dense_and_spanning_rows(self):
        self.assertEqual(len(self.cases), 9)
        random = Random(20261130)
        rows = [b"", b"\x00\xff" * 170_000] + [
            random.randbytes(random.randrange(65)).replace(b"\n", b"\x00")
            for _ in range(12_001)]
        rows.append(b"tail\r")
        raw = b"\n".join(rows)
        wanted = b"\n".join(f"{i}\t".encode() + row for i, row in enumerate(rows, 1))
        result = self.invoke(self.executable, "-", "-", content=raw)
        self.assertEqual((result.returncode,result.stdout,result.stderr),(0,wanted,b""))

    def variant(self, label):
        graph = self.root / (label + ".spg.json")
        copyfile(self.graph, graph)
        snapshot = json.loads(graph.read_bytes())
        nodes = snapshot["nodes"]
        (fold, model), = [(int(node), spec) for node,spec in nodes.items() if spec["kind"] == "fold_file"]
        return graph, snapshot, fold, model

    def build_changed(self, graph, revision, label, edits):
        reply, applied = call(self.compiler, graph, "apply", dict(revision=revision, edits=edits))
        self.assertFalse(reply["isError"], applied)
        reply, built = call(self.compiler, graph, "build", dict(output=label,revision=revision+1))
        self.assertFalse(reply["isError"], built)
        return self.root / label

    def test_output_limit_counts_every_part_and_the_preserved_lf(self):
        graph, snapshot, fold, model = self.variant("limit")
        output = model["output"] | {"max_bytes": 7}
        capped = self.build_changed(graph,snapshot["revision"],"limit",[
            dict(op="replace",id=fold,node=model | {"output":output})])
        first = self.invoke(capped,"-","-",content=b"x\ny")
        self.assertEqual((first.returncode,first.stdout,first.stderr),(0,b"1\tx\n2\ty",b""))
        target = self.root / "capped-output"
        target.write_bytes(b"original")
        for destination in ("-", str(target)):
            fail = self.invoke(capped,"-",destination,content=b"x\ny\n")
            self.assertEqual((fail.returncode,fail.stdout,fail.stderr),
                             (65,b"",b'{"error":"limit_reached"}\n'))
            self.assertEqual(target.read_bytes(),b"original")
        self.assertFalse(list(self.root.glob(".mizume-output.*")))

    def test_exact_unsigned_decimal_and_captured_bytes(self):
        graph, snapshot, fold, model = self.variant("captures")
        nodes = snapshot["nodes"]
        entry = snapshot["entry"]
        main = nodes[str(entry)]
        e = GraphEdits(snapshot["revision"],snapshot["next_id"])
        parameter = e.node("parameter",name="prefix",ty="byte_view")
        captured = e.node("parameter",name="prefix",ty="byte_view")
        prefix = e.read(captured)
        captures = [dict(binding=captured,**{"from":parameter})]
        line = model["line"] | {"captures":captures}
        ordinal = line.pop("ordinal")
        prior = e.read(model["state"])
        one = e.node("size", value=1)
        output = model["output"] | {"line_parts":[dict(kind="view",value=prefix),
                                                  *model["output"]["line_parts"]]}
        edits = [
            *e.requests[1:],
            dict(op="replace",id=entry,node=main | {"params":[*main["params"],parameter]}),
            dict(op="replace",id=fold,node=model | {"line":line,"output":output}),
            dict(op="replace",id=model["state"],node=dict(kind="parameter",name="number",ty="size")),
            dict(op="replace",id=model["initial"],node=dict(kind="size",value=str(2**64-2))),
            dict(op="replace",id=model["update"],node=dict(kind="binary",op="size_add",left=prior,right=one)),
            dict(op="replace",id=model["output"]["line_parts"][0]["value"],
                 node=dict(kind="read",binding=model["state"])),
            dict(op="remove",id=ordinal),
        ]
        executable = self.build_changed(graph,snapshot["revision"],"captures",edits)
        result = self.invoke(executable,"-","-",b"[\xff]",content=b"x\ny")
        self.assertEqual((result.returncode,result.stdout,result.stderr),
                         (0,b"[\xff]18446744073709551615\tx\n[\xff]0\ty",b""))

    def test_fixed_ordinal_layout_matches_general_rendering(self):
        fixed, saved, fold, model = self.variant("fixed")
        parts = model["output"]["line_parts"]
        parts = [dict(kind="literal",bytes=[0,60]),dict(kind="literal",bytes=[]),
                 dict(kind="literal",bytes=[91]),parts[0],dict(kind="literal",bytes=[93,62]),
                 parts[2],dict(kind="literal",bytes=[255])]
        output = model["output"] | {"line_parts":parts}
        direct = self.build_changed(fixed,saved["revision"],"fixed",[
            dict(op="replace",id=fold,node=model | {"output":output})])

        general, saved, fold, model = self.variant("general")
        e = GraphEdits(saved["revision"],saved["next_id"])
        yes, no = (e.node("bool",value=value) for value in (True,False))
        condition = e.binary("or",yes,no)
        ordinary = self.build_changed(general,saved["revision"],"general",[
            *e.requests[1:],dict(op="remove",id=model["output"]["keep_line"]),
            dict(op="replace",id=fold,node=model | {"output":output | {"keep_line":condition}})])
        rows = [b""] * 100 + [b"X" * 33_017,b"last"]
        data = b"\n".join(rows)
        expected = b"\n".join(
            b"\0<[" + str(number).encode() + b"]>" + row + b"\xff"
            for number,row in enumerate(rows,1))
        for program in (direct,ordinary):
            result = self.invoke(program,"-","-",content=data)
            self.assertEqual((result.returncode,result.stdout,result.stderr),(0,expected,b""))

    def test_rejects_wrong_part_type_and_competing_output_shapes(self):
        graph, snapshot, fold, model = self.variant("invalid")
        baseline = graph.read_bytes()
        parts = model["output"]["line_parts"]
        wrong = dict(op="replace",id=parts[0]["value"],node=dict(kind="bool",value=False))
        e = GraphEdits(snapshot["revision"],snapshot["next_id"])
        first, last = (e.node("size",value=value) for value in (1,3))
        ambiguous_output = model["output"] | {"line_range":dict(start=first,end=last)}
        ambiguous = [*e.requests[1:],dict(op="replace",id=fold,node=model | {"output":ambiguous_output})]
        large = [dict(op="replace",id=fold,node=model | {
            "output":model["output"] | {"line_parts":[*parts,dict(kind="literal",bytes=[65]*4096)]}})]
        wrong_ordinal = dict(op="replace",id=model["line"]["ordinal"],
                             node=dict(kind="parameter",name="ordinal",ty="i32"))
        for code, edits in (("type_mismatch",[wrong]),("invalid_line_parts",ambiguous),
                            ("invalid_line_parts",large),("invalid_line_binding",[wrong_ordinal])):
            reply, refused = call(self.compiler,graph,"apply",dict(revision=snapshot["revision"],edits=edits))
            self.assertTrue(reply["isError"],refused)
            self.assertIn(code,{item["code"] for item in refused["diagnostics"]})
            self.assertEqual(graph.read_bytes(),baseline)
