"""Check two borrowed file inputs, exact output, and atomic rejection."""
import json
from pathlib import Path
from random import Random
from subprocess import run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.files.components import publish_component
from benchmarks.support import GraphEdits, ROOT, call, regression_binary

COMPONENT = ROOT / "apps/line-mask/mask.component.json"


class LineMaskTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.root = Path(temporary.name).resolve()
        cls.compiler = regression_binary()
        cls.program = cls.root / "line-mask"
        evidence = publish_component(cls.compiler, cls.root / "mask.spg.json", COMPONENT)
        cls.saved_checks = len(evidence["verified_requirements"])

    def invoke(self, source, flags, destination):
        result = run([self.program, source, flags, destination], capture_output=True, timeout=12)
        self.assertFalse(list(self.root.glob(".mizume-output.*")))
        return result

    def test_keeps_exact_selected_lines_and_rejects_late_invalid_masks(self):
        self.assertEqual(self.saved_checks, 18)
        source, flags, destination = (self.root / name for name in ("source", "flags", "destination"))
        rng = Random(28)
        data = [bytes(rng.choice(b"ab\x00\xff\r") for _ in range(rng.randrange(5, 70))) + b"\n"
                for _ in range(20_000)]
        data[299] = b"\xff" * 100_002 + b"\r\n"
        data[-1] = b"last\x00row"
        choices = [rng.choice((b"0", b"1")) for _ in data]
        choices[-1] = choices[299] = b"1"
        labels = [choice + (b"\r\n" if index % 2 else b"\n") for index, choice in enumerate(choices)]
        labels[-1] = b"1"
        original = b"".join(data)
        mask = b"".join(labels)
        source.write_bytes(original)
        flags.write_bytes(mask)
        destination.write_bytes(b"old")
        expect = b"".join(row for row, choice in zip(data, choices, strict=True) if choice == b"1")
        result = self.invoke(source, flags, destination)
        self.assertEqual((result.returncode, result.stderr), (0, b""))
        self.assertEqual(json.loads(result.stdout), dict(kept=choices.count(b"1"), rows=len(data)))
        self.assertEqual(destination.read_bytes(), expect)
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(flags.read_bytes(), mask)

        # Several output buffers have already been written when the bad row is found.
        for ending, error in ((b"2", "invalid_mask"), (b"", "mask_too_short")):
            flags.write_bytes(b"".join(labels[:-1]) + ending)
            result = self.invoke(source, flags, destination)
            self.assertEqual((result.returncode, result.stdout), (65, b""))
            self.assertEqual(json.loads(result.stderr), dict(error=error, line=len(data)))
            self.assertEqual(destination.read_bytes(), expect)
            self.assertEqual(source.read_bytes(), original)

    def test_pair_publication_shares_the_stream_effect_and_binding_checks(self):
        graph = self.root / "mask.spg.json"
        saved = graph.read_bytes()
        state = json.loads(saved)
        fold_id, fold = next((int(node_id), node) for node_id, node in state["nodes"].items()
                             if node["kind"] == "fold_line_pair")
        reply, overview = call(self.compiler, graph, "overview", dict(names=["line_mask"],
                                                                     include_file_effects=True))
        self.assertFalse(reply["isError"], overview)
        effects = overview["roots"][0]["file_effects"]
        self.assertEqual(effects["stream_read"]["operation"], fold_id)
        self.assertEqual(effects["stream_write"]["operation"], fold_id)
        edits = [dict(op="replace", id=fold_id, node=dict(fold, output=dict(fold["output"], stdout_on_dash=False)))]
        reply, rejected = call(self.compiler, graph, "apply", dict(revision=state["revision"], edits=edits))
        self.assertTrue(reply["isError"], rejected)
        self.assertIn("invalid_stdout_used", {issue["code"] for issue in rejected["diagnostics"]})
        self.assertEqual(graph.read_bytes(), saved)

    def test_cannot_escape_the_output_policy_or_publish_at_the_end_of_the_entry(self):
        for mode, expected in (("write", "file_path_not_allowed"),
                               ("entry", "incompatible_output_commit")):
            with self.subTest(mode=mode):
                source = json.loads(COMPONENT.read_bytes())
                policy, = [node for node in source["nodes"].values() if "allowed_file_effects" in node]
                output = next(item["parameter"] for item in policy["allowed_file_effects"]
                              if item["effect"] == "write")
                if mode == "write":
                    allowed = policy["allowed_file_effects"]
                    wrong_destination = allowed[0]["parameter"]
                    next(item for item in allowed if item["effect"] == "write")["parameter"] = wrong_destination
                else:
                    policy["publish_output_on_success"] = output
                component = self.root / f"blocked-{mode}.component.json"
                component.write_text(json.dumps(source))
                target = self.root / f"blocked-{mode}.spg.json"
                reply, evidence = call(self.compiler, target, "apply", dict(
                    revision=0, edits=[dict(op="assemble_component", component=component.name)]))
                self.assertTrue(reply["isError"], evidence)
                self.assertIn(expected, {issue["code"] for issue in evidence["diagnostics"]})
                self.assertFalse(target.exists())

    def test_orders_multiple_writes_and_checks_progress_and_output_capacity(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / "pair.spg.json"
            e = GraphEdits()
            left, right, destination = [e.node("parameter", name=name, ty="path")
                                        for name in ("left", "right", "destination")]
            status = e.node("let", name="status", ty="i32", value=e.integer(0))
            state = e.node("parameter", name="rows", ty="i32")
            initial = e.integer(0)
            update = e.binary("add", e.read(state), e.integer(1))
            a, b = [dict(path=e.read(path), binding=e.node("parameter", name="line", ty="byte_view"),
                         present=e.node("parameter", name="present", ty="bool")) for path in (left, right)]
            output = dict(path=e.read(destination), max_bytes=6, keep_left=e.read(a["present"]),
                          keep_right=e.read(b["present"]))
            pair = dict(left=a, right=b, initial=initial, state=state, update=update, status=status,
                        output=output, max_line_bytes=8, max_buffer_bytes=1)
            folding = e.node("fold_line_pair", **pair)
            steps = e.node("let", name="steps", ty="i32", value=folding)
            entry = e.node("function", name="join", params=[left, right, destination], returns="i32",
                           body=e.node("block", statements=[status, steps]),
                           result=e.binary("add", e.read(steps), e.read(status)))
            e.requests.append(dict(op="set_entry", entry=entry))
            e.commit(self.compiler, graph)
            a_file, b_file, output_file = (root / name for name in ("a", "b", "result"))
            a_file.write_bytes(b"A\n")
            b_file.write_bytes(b"B\nC\n")

            def execute(label, status, expected):
                output_file.write_bytes(b"previous")
                reply, evidence = call(self.compiler, graph, "build", dict(output=label))
                self.assertFalse(reply["isError"], evidence)
                native = run([root / label, a_file, b_file, output_file], capture_output=True, timeout=12)
                self.assertEqual((native.returncode, native.stdout, native.stderr), (status, b"", b""))
                self.assertEqual(output_file.read_bytes(), expected)
                self.assertFalse(list(root.glob(".mizume-output.*")))

            execute("ordered", 2, b"A\nB\nC\n")
            limit = dict(op="replace", id=folding, node=dict(kind="fold_line_pair", **dict(pair, output=dict(output, max_bytes=5))))
            reply, updated = call(self.compiler, graph, "apply", dict(revision=1, edits=[limit]))
            self.assertFalse(reply["isError"], updated)
            execute("capped", 65, b"previous")
            advance = dict(op="insert", node=dict(kind="bool", value=False))
            invalid = dict(op="replace", id=folding, node=dict(kind="fold_line_pair", **dict(pair, left=dict(a, advance=e.next_id))))
            reply, updated = call(self.compiler, graph, "apply", dict(revision=2, edits=[advance, invalid]))
            self.assertFalse(reply["isError"], updated)
            execute("stationary", 65, b"previous")
            saved = graph.read_bytes()
            early_output = dict(op="replace", id=folding,
                                node=dict(kind="fold_line_pair", **pair, until=e.next_id))
            reply, updated = call(self.compiler, graph, "apply", dict(revision=3, edits=[early_output]))
            self.assertTrue(reply["isError"], updated)
            self.assertIn("invalid_fold_output", {issue["code"] for issue in updated["diagnostics"]})
            self.assertEqual(graph.read_bytes(), saved)
