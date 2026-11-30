"""Check bounded key retention and output publication in native programs."""

from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import GraphEdits, call, regression_binary


def counting_program(limits, accept=True, read_current_row=False):
    graph = GraphEdits()
    source = graph.node("parameter", name="source", ty="path")
    destination = graph.node("parameter", name="destination", ty="path")
    status = graph.node("let", name="status", ty="i32", value=graph.integer(0))
    state = graph.node("parameter", name="state", ty="bool")
    row = graph.node("parameter", name="row", ty="byte_view")
    key = graph.node("parameter", name="key", ty="byte_view")
    count = graph.node("parameter", name="count", ty="size")
    parts = [
        dict(kind="view", value=graph.read(row if read_current_row else key)),
        dict(kind="literal", bytes=[9]),
        dict(kind="decimal", value=graph.read(count)),
        dict(kind="literal", bytes=[10]),
    ]
    output = dict(
        path=graph.read(destination), stdout_on_dash=True, max_bytes=13,
        keep_line=graph.node("bool", value=True),
        line_range=dict(start=graph.node("size", value=0),
                        end=graph.node("view_len", view=graph.read(row))),
        count_keys=dict(limits, key=key, count=count, parts=parts),
    )
    if not accept:
        output["accept"] = graph.node("bool", value=False)
    fold = graph.node(
        "fold_file", path=graph.read(source), initial=graph.node("bool", value=False), state=state,
        update=graph.read(state), line=dict(binding=row, max_bytes=32), max_buffer_bytes=3,
        status=status, stdin_max_bytes=1024, output=output,
    )
    body = graph.node("block", statements=[status, graph.node("discard", value=fold)])
    entry = graph.node("function", name="count", params=[source, destination],
                       returns="i32", result=graph.read(status), body=body)
    graph.node(
        "requirement", statement="Return grouped counts for non-adjacent keys", targets=[entry],
        retained=True, exit_code=0 if accept else 65, argv=["-", "-"],
        streams=dict(stdin="bc\nab\nbc\n", stdout="ab\t1\nbc\t2\n" if accept else "", stderr=""),
    )
    return [*graph.requests[1:], dict(op="set_entry", entry=entry)]


class LineKeyCountsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.root = Path(directory.name).resolve()
        cls.compiler = regression_binary()
        cls.binary = cls.root / "count"
        reply, evidence = call(cls.compiler, cls.root / "count.spg.json", "deliver", dict(
            revision=0, output=cls.binary.name,
            edits=counting_program(dict(max_keys=3, max_key_bytes=4)),
        ))
        if reply["isError"]:
            raise ValueError(evidence)

    def test_counts_complete_keys_in_byte_order_across_windows(self):
        keys = b"bc\nab\nbc\n\nab"
        expected = b"\t1\nab\t2\nbc\t2\n"
        source = self.root / "keys"
        source.write_bytes(keys)
        file = run([self.binary, source, "-"], capture_output=True, timeout=5)
        pipe = run([self.binary, "-", "-"], input=keys, capture_output=True, timeout=5)
        for result in (file, pipe):
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, expected, b""))

        # Both two-byte keys can occupy the same cache slot, and an empty key
        # inserted before them shifts their positions in the sorted table.
        collision = run([self.binary, "-", "-"], input=b"db\ncC\n\ndb\ncC\ndb\n",
                        capture_output=True, timeout=5)
        self.assertEqual((collision.returncode, collision.stdout, collision.stderr),
                         (0, b"\t1\ncC\t2\ndb\t3\n", b""))

        empty = run([self.binary, "-", "-"], input=b"", capture_output=True, timeout=5)
        self.assertEqual((empty.returncode, empty.stdout, empty.stderr), (0, b"", b""))

    def test_late_capacity_and_key_failures_preserve_the_previous_output(self):
        destination = self.root / "published"
        for condition, data in (
            ("distinct keys", b"a\nb\nc\nd\n"),
            ("key bytes", b"a\nbb\nccc\n"),
            ("output bytes", b"ab\nbc\n\n" * 10),
            ("long input row", b"a\n" + b"b" * 33 + b"\n"),
        ):
            with self.subTest(condition=condition):
                destination.write_bytes(b"previous result")
                result = run([self.binary, "-", destination], input=data,
                             capture_output=True, timeout=5)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (65, b"", b""))
                self.assertEqual(destination.read_bytes(), b"previous result")

    def test_publication_error_does_not_replace_a_directory(self):
        destination = self.root / "directory"
        destination.mkdir()
        marker = destination / "marker"
        marker.write_bytes(b"previous")
        result = run([self.binary, "-", destination], input=b"ab\n",
                     capture_output=True, timeout=5)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (74, b"", b""))
        self.assertEqual(marker.read_bytes(), b"previous")

    def test_final_rejection_preserves_outputs_after_all_rows_were_selected(self):
        binary = self.root / "reject"
        reply, evidence = call(self.compiler, self.root / "reject.spg.json", "deliver", dict(
            revision=0, output=binary.name,
            edits=counting_program(dict(max_keys=3, max_key_bytes=4), accept=False),
        ))
        self.assertFalse(reply["isError"], evidence)
        destination = self.root / "previous"
        destination.write_bytes(b"previous result")
        for sink in (destination, "-"):
            result = run([binary, "-", sink], input=b"bc\nab\n", capture_output=True, timeout=5)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (65, b"", b""))
        self.assertEqual(destination.read_bytes(), b"previous result")

    def test_graph_rejects_an_unusable_key_limit(self):
        output = self.root / "invalid"
        reply, evidence = call(self.compiler, self.root / "invalid.spg.json", "deliver", dict(
            revision=0, output=output.name,
            edits=counting_program(dict(max_keys=0, max_key_bytes=4)),
        ))
        self.assertTrue(reply["isError"], evidence)
        self.assertIn("invalid_line_key_counts", str(evidence))
        self.assertFalse(output.exists())

    def test_key_parts_cannot_read_the_current_input_row(self):
        output = self.root / "invalid-renderer"
        reply, evidence = call(self.compiler, self.root / "invalid-renderer.spg.json", "deliver", dict(
            revision=0, output=output.name,
            edits=counting_program(dict(max_keys=3, max_key_bytes=4), read_current_row=True),
        ))
        self.assertTrue(reply["isError"], evidence)
        self.assertIn("scope", str(evidence))
        self.assertFalse(output.exists())
