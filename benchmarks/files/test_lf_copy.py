"""Exercise bounded native file replacement and both declared path effects."""
import json
from pathlib import Path
from random import Random
from shutil import copyfile
from subprocess import run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import GraphEdits, ROOT, call, regression_binary

COMPONENT = ROOT / "apps/lf-copy/copy.component.json"


class LfCopyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.compiler = regression_binary()
        temporary = TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.root = Path(temporary.name).resolve()
        cls.graph = cls.root / "copy.spg.json"
        copyfile(COMPONENT, cls.root / COMPONENT.name)
        reply, evidence = call(cls.compiler, cls.graph, "deliver", dict(
            revision=0, output="lf-copy",
            edits=[dict(op="assemble_component", component=COMPONENT.name)]))
        if reply["isError"]:
            raise ValueError(evidence)
        cls.saved_cases = evidence["verified_requirements"]
        cls.executable = cls.root / "lf-copy"

    def invoke(self, executable, source, destination):
        return run([executable, source, destination], cwd=self.root, capture_output=True, timeout=12)

    def test_preserves_octets_and_resolves_crlf_across_buffer_windows(self):
        self.assertEqual(len(self.saved_cases), 7)
        random = Random(76)
        source = self.root / "source"
        output = self.root / "target"
        cases = [b"\r", b"\r\r\n\r", random.randbytes(256*1024),
                 b"a" * 131071 + b"\r\nb\r",
                 (b"\n\r\na\r\r\n\xff\x00" * 1000000) + b"\r"]
        for data in cases:
            source.write_bytes(data)
            output.write_bytes(b"Keep this output until successful replacement")
            result = self.invoke(self.executable, source, output)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))
            self.assertEqual(output.read_bytes(), data.replace(b"\r\n", b"\n"))
            self.assertEqual(source.read_bytes(), data)
            self.assertFalse(list(self.root.glob(".mizume-output.*")))

    def test_discards_partial_output_on_quota_invalid_final_byte_or_rename_failure(self):
        source = self.root / "partial-input"
        source.write_bytes(b"\r\n" * 160000 + b"\r")
        destination = self.root / "partial-output"
        destination.write_bytes(b"old")
        snapshot = json.loads(self.graph.read_bytes())
        (fold_id, fold), = [(int(id), node) for id, node in snapshot["nodes"].items()
                            if node["kind"] == "fold_file"]
        end = fold["output"]["on_end"][0]["value"]
        variants = (
            ("quota", dict(op="replace", id=fold_id, node=dict(
                fold, output=dict(fold["output"], max_bytes=70000))), 65),
            ("invalid-final", dict(op="replace", id=end, node=dict(kind="i32", value=256)), 65),
        )
        for label, edit, status in variants:
            variant = self.root / (label + ".spg.json")
            copyfile(self.graph, variant)
            reply, applied = call(self.compiler, variant, "apply", dict(revision=1, edits=[edit]))
            self.assertFalse(reply["isError"], applied)
            reply, built = call(self.compiler, variant, "build", dict(output=label, revision=2))
            self.assertFalse(reply["isError"], built)
            self.assertEqual(self.invoke(self.root / label, source, destination).returncode, status)
            self.assertEqual(destination.read_bytes(), b"old")
            self.assertFalse(list(self.root.glob(".mizume-output.*")))

        directory = self.root / "must-remain-directory"
        directory.mkdir()
        child = directory / "old"
        child.write_bytes(b"existing")
        self.assertEqual(self.invoke(self.executable, source, directory).returncode, 74)
        self.assertEqual(child.read_bytes(), b"existing")
        self.assertFalse(list(self.root.glob(".mizume-output.*")))

    def test_rejects_an_unapproved_output_path_and_an_entry_scoped_commit(self):
        graph = self.root / "policy.spg.json"
        copyfile(self.graph, graph)
        baseline = graph.read_bytes()
        nodes = json.loads(baseline)["nodes"]
        policy, = [node for node in nodes.values() if "allowed_file_effects" in node]
        read, write = policy["allowed_file_effects"]
        variants = (
            (dict(policy, allowed_file_effects=[read]), "file_effect_not_allowed"),
            (dict(policy, publish_output_on_success=write["parameter"]), "incompatible_output_commit"),
        )
        for changed, code in variants:
            reply, rejected = call(self.compiler, graph, "apply", dict(revision=1, edits=[
                dict(op="insert", node=changed)]))
            self.assertTrue(reply["isError"], rejected)
            self.assertIn(code, [diagnostic["code"] for diagnostic in rejected["diagnostics"]])
            self.assertEqual(graph.read_bytes(), baseline)

        before = json.loads(baseline)
        edits = GraphEdits(before["revision"], before["next_id"])
        input = edits.node("parameter", name="input", ty="path")
        output = edits.node("parameter", name="output", ty="path")
        flag = edits.node("parameter", name="observe", ty="bool")
        invoke = edits.node("call", function=before["entry"], args=[edits.read(input), edits.read(output)])
        checking = edits.function("check_conditional", [input, output, flag], invoke)
        edits.node("requirement", statement="Read-only mode also applies through a call",
                   targets=[checking], retained=True, allowed_file_effects=dict(
                       when=dict(parameter=flag, equals=True), allow=["read"]))
        reply, rejected = call(self.compiler, graph, "apply", dict(revision=1, edits=edits.requests[1:]))
        self.assertTrue(reply["isError"], rejected)
        self.assertEqual(rejected["diagnostics"][0]["file_effect"]["effect"], "write")
        self.assertEqual(graph.read_bytes(), baseline)
