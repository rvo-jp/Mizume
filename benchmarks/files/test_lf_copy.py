"""Exercise bounded native file replacement and both declared path effects."""
import json
from pathlib import Path
from random import Random
from shutil import copyfile
from subprocess import run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import GraphEdits, ROOT, call, observe_stop_before_eof, regression_binary

COMPONENT = ROOT / "apps/lf-copy/copy.component.json"
TEXT_LIBRARY = ROOT / "stdlib/text.spg.json"


class LfCopyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.compiler = regression_binary()
        temporary = TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.root = Path(temporary.name).resolve()
        cls.graph = cls.root / "copy.spg.json"
        copyfile(COMPONENT, cls.root / COMPONENT.name)
        copyfile(TEXT_LIBRARY, cls.root / TEXT_LIBRARY.name)
        reply, evidence = call(cls.compiler, cls.graph, "deliver", dict(
            revision=0, output="lf-copy",
            edits=[dict(op="assemble_component", component=COMPONENT.name)]))
        if reply["isError"]:
            raise ValueError(evidence)
        cls.saved_cases = evidence["verified_requirements"]
        cls.executable = cls.root / "lf-copy"

    def invoke(self, executable, source, destination, *arguments):
        return run([executable, *arguments, source, destination], cwd=self.root, capture_output=True, timeout=12)

    def test_preserves_octets_and_resolves_crlf_across_buffer_windows(self):
        self.assertEqual(len(self.saved_cases), 16)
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

    def test_piped_bytes_and_late_utf8_rejection_keep_atomic_output(self):
        output = self.root / "pipe-output"
        content = b"a\r\n" * 110_000 + b"last\r"
        args = [self.executable, "--encoding", "utf8", "-", output]
        good = run(args, input=content, capture_output=True, timeout=12)
        self.assertEqual((good.returncode, good.stdout, good.stderr), (0, b"", b""))
        self.assertEqual(output.read_bytes(), content.replace(b"\r\n", b"\n"))
        output.write_bytes(b"old")
        early = observe_stop_before_eof(args, b"line\n\xff")
        self.assertEqual((early.returncode, early.stdout, early.stderr), (65, b"", b""))
        self.assertEqual(output.read_bytes(), b"old")
        bad = run(args, input=content + b"\xe2\x82", capture_output=True, timeout=12)
        self.assertEqual((bad.returncode, bad.stdout, bad.stderr), (65, b"", b""))
        self.assertEqual(output.read_bytes(), b"old")
        self.assertFalse(list(self.root.glob(".mizume-output.*")))

    def test_validates_all_input_before_publishing_to_stdout(self):
        args = [self.executable, "--encoding", "utf8", "-", "-"]
        payload = b"a\r\n" * 100_001 + b"last\r"
        hyphen = self.root / "-"
        hyphen.write_bytes(b"a path named dash")
        success = run(args, input=payload, cwd=self.root, capture_output=True, timeout=12)
        self.assertEqual((success.returncode, success.stdout, success.stderr),
                         (0, payload.replace(b"\r\n", b"\n"), b""))
        refused = run(args, input=payload+b"\xe2\x82", cwd=self.root, capture_output=True, timeout=12)
        self.assertEqual((refused.returncode, refused.stdout, refused.stderr), (65, b"", b""))
        with hyphen.open("rb") as read_only:
            result = run(args, input=b"a\r\n", cwd=self.root, stdout=read_only, timeout=12)
        self.assertEqual(result.returncode, 74)
        self.assertEqual(hyphen.read_bytes(), b"a path named dash")

        variant = self.root / "stdout-limit.spg.json"
        copyfile(self.graph, variant)
        nodes = json.loads(variant.read_bytes())["nodes"]
        (fold, original), = [(int(id), node) for id, node in nodes.items() if node["kind"] == "fold_file"]
        capped = dict(original, output=dict(original["output"], max_bytes=12))
        reply, built = call(self.compiler, variant, "apply", dict(revision=1, edits=[
                            dict(op="replace", id=fold, node=capped)]))
        self.assertFalse(reply["isError"], built)
        reply, built = call(self.compiler, variant, "build", dict(output="stdout-capped"))
        self.assertFalse(reply["isError"], built)
        result = run([self.root / "stdout-capped", "-", "-"], input=payload, capture_output=True, timeout=12)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (65, b"", b""))

    def test_stdout_used_reports_only_a_successful_publication(self):
        graph = self.root / "output-mode.spg.json"
        e = GraphEdits()
        source = e.node("parameter", name="source", ty="path")
        destination = e.node("parameter", name="destination", ty="path")
        prior = e.node("parameter", name="prior", ty="bool")
        used = e.node("let", name="used", ty="bool", value=e.read(prior))
        status = e.node("let", name="result", ty="i32", value=e.integer(0))
        state, byte = e.parameters(["state", "byte"])
        output = dict(path=e.read(destination), max_bytes=1, stdout_on_dash=True,
                      stdout_used=used, on_byte=[dict(value=e.read(byte))])
        fold = dict(kind="fold_file", path=e.read(source), initial=e.integer(0), state=state, byte=byte,
                    update=e.read(state), max_buffer_bytes=8, status=status, output=output)
        transform = e.node(**fold)
        routed = e.node("if_value", condition=e.read(used), when_true=e.integer(1),
                        when_false=e.integer(0), returns="i32")
        entry = e.node("function", name="route", params=[source, destination, prior], returns="i32",
                       body=e.node("block", statements=[used, status, e.node("discard", value=transform)]),
                       result=e.binary("add", e.read(status), routed))
        e.requests.append(dict(op="set_entry", entry=entry))
        e.node("command_line", entry=entry, help="Usage: route SOURCE DESTINATION PRIOR\n")
        e.commit(self.compiler, graph)
        saved = graph.read_bytes()
        for changed in (dict(output, stdout_on_dash=False), dict(output, stdout_used=prior)):
            edits = [dict(op="replace", id=transform, node=dict(fold, output=changed))]
            reply, rejected = call(self.compiler, graph, "apply", dict(revision=1, edits=edits))
            self.assertTrue(reply["isError"], rejected)
            self.assertIn("invalid_stdout_used", {row["code"] for row in rejected["diagnostics"]})
            self.assertEqual(graph.read_bytes(), saved)
        reply, built = call(self.compiler, graph, "build", dict(output="route"))
        self.assertFalse(reply["isError"], built)

        incoming, outgoing = self.root / "route-in", self.root / "-"
        cases = (
            (b"a", "./-", "true", 0, b"", b"a"),
            (b"a", "-", "false", 1, b"a", b"old"),
            (b"ab", "./-", "true", 66, b"", b"old"),
            (b"ab", "-", "false", 65, b"", b"old"),
        )
        for data, target, prior_value, code, stdout, file_bytes in cases:
            with self.subTest(target=target, data=data):
                incoming.write_bytes(data)
                outgoing.write_bytes(b"old")
                observed = run([self.root / "route", incoming, target, prior_value], cwd=self.root,
                               capture_output=True, timeout=8)
                self.assertEqual((observed.returncode, observed.stdout, observed.stderr), (code, stdout, b""))
                self.assertEqual(outgoing.read_bytes(), file_bytes)

    def test_discards_partial_output_on_quota_invalid_final_byte_or_rename_failure(self):
        source = self.root / "partial-input"
        source.write_bytes(b"\r\n" * 160000 + b"\r")
        destination = self.root / "partial-output"
        destination.write_bytes(b"old")
        snapshot = json.loads(self.graph.read_bytes())
        (fold_id, fold), = [(int(id), node) for id, node in snapshot["nodes"].items()
                            if node["kind"] == "fold_file" and "accept" not in node["output"]]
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
        invoke = edits.node("call", function=before["entry"], args=[edits.read(input), edits.read(output), edits.node("bool", value=False)])
        checking = edits.function("check_conditional", [input, output, flag], invoke)
        edits.node("requirement", statement="Read-only mode also applies through a call",
                   targets=[checking], retained=True, allowed_file_effects=dict(
                       when=dict(parameter=flag, equals=True), allow=["read"]))
        reply, rejected = call(self.compiler, graph, "apply", dict(revision=1, edits=edits.requests[1:]))
        self.assertTrue(reply["isError"], rejected)
        self.assertEqual(rejected["diagnostics"][0]["file_effect"]["effect"], "write")
        self.assertEqual(graph.read_bytes(), baseline)

    def test_rejecting_each_updated_state_also_cancels_an_identity_window(self):
        graph = self.root / "reject-window.spg.json"
        copyfile(self.graph, graph)
        snapshot = json.loads(graph.read_bytes())
        (fold_id, fold), = [(int(id), node) for id, node in snapshot["nodes"].items()
                           if node["kind"] == "fold_file" and "accept" not in node["output"]]
        rejection = snapshot["next_id"]
        candidate = dict(fold, output=dict(fold["output"], reject_when=rejection))
        reply, applied = call(self.compiler, graph, "apply", dict(revision=1, edits=[
            dict(op="insert", node=dict(kind="bool", value=True)),
            dict(op="replace", id=fold_id, node=candidate)]))
        self.assertFalse(reply["isError"], applied)
        reply, built = call(self.compiler, graph, "build", dict(output="reject-window", revision=2))
        self.assertFalse(reply["isError"], built)
        source = self.root / "identity-source"
        source.write_bytes(b"x" * 290000)
        destination = self.root / "identity-destination"
        destination.write_bytes(b"previous")
        result = self.invoke(self.root / "reject-window", source, destination)
        self.assertEqual(result.returncode, 65, result)
        self.assertEqual(destination.read_bytes(), b"previous")
        self.assertFalse(list(self.root.glob(".mizume-output.*")))

    def test_file_validation_has_its_own_state_scope(self):
        graph = self.root / "independent-state.spg.json"
        copyfile(self.graph, graph)
        before = graph.read_bytes()
        nodes = json.loads(before)["nodes"]
        fold, = [node for node in nodes.values() if node["kind"] == "fold_file"]
        update = fold["output"]["validation"]["update"]
        reply, refused = call(self.compiler, graph, "apply", dict(revision=1, edits=[
            dict(op="replace", id=update, node=dict(kind="read", binding=fold["state"])),
            *(dict(op="remove", id=argument) for argument in nodes[str(update)]["args"])]))
        self.assertTrue(reply["isError"], refused)
        self.assertIn("binding_out_of_scope", [diagnostic["code"] for diagnostic in refused["diagnostics"]])
        self.assertEqual(graph.read_bytes(), before)

    def test_validates_before_committing_even_after_writing_several_windows(self):
        source = self.root / "encoding-input"
        output = self.root / "encoding-output"
        prefix = b"x" * (3 * 131072 - 1)
        for invalid in (b"\xed\xa0\x80", b"\xe2\x82", b"\xf4\x90\x80\x80"):
            data = prefix + invalid
            source.write_bytes(data)
            output.write_bytes(b"existing")
            result = self.invoke(self.executable, source, output, "--encoding", "utf8")
            self.assertEqual(result.returncode, 65, result)
            self.assertEqual(output.read_bytes(), b"existing")
            self.assertEqual(source.read_bytes(), data)
            self.assertFalse(list(self.root.glob(".mizume-output.*")))
        valid = prefix + "𝄞\r\n東京\r".encode()
        source.write_bytes(valid)
        result = self.invoke(self.executable, source, output, "--encoding", "utf8")
        self.assertEqual(result.returncode, 0, result)
        self.assertEqual(output.read_bytes(), valid.replace(b"\r\n", b"\n"))
        for arguments in (["--encoding", "latin1"], ["--encoding", "utf8", "--encoding", "bytes"]):
            result = self.invoke(self.executable, source, output, *arguments)
            self.assertEqual(result.returncode, 64, result)
            self.assertTrue(result.stderr.startswith(b"Usage: lf-copy"))
