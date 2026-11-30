"""Exercise positioned reads across pathname changes and file-budget boundaries."""
from os import mkfifo, replace
import json
from pathlib import Path
from select import select
from subprocess import PIPE, Popen, run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import GraphEdits, call, regression_binary


class FileInputRangeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.compiler = regression_binary()

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.graph = self.root / "ranges.spg.json"
        self.source = self.root / "input"
        self.destination = self.root / "output"
        self.binary = self.root / "ranges"
        self.offset = (1 << 32) + 3
        with self.source.open("wb") as file:
            file.write(b"head")
            file.seek(self.offset)
            file.write(b"tail")
        self.destination.write_bytes(b"previous")

    def build(self, *, argument_limit=8, shared_limit=8, range_limit=4):
        edit = GraphEdits()
        source = edit.node("parameter", name="source", ty="path")
        destination = edit.node("parameter", name="destination", ty="path")
        control = edit.node("parameter", name="control", ty="path")
        extent = edit.node("parameter", name="extent", ty="size")
        scope = edit.node("with_file_input", path=edit.read(source), extent=extent, body=0)
        opener = edit.requests[-1]["node"]

        def size(value):
            return edit.node("size", value=str(value))

        def ranged(name, offset):
            return edit.node("byte_buffer", name=name, range=dict(input=scope, offset=offset, length=size(4)))

        head = ranged("head", size(0))
        remember = edit.node("save_bytes", buffer=head, path=edit.read(destination))
        ready = edit.node("byte_buffer", name="ready")
        marker = edit.node("append_text", buffer=ready, text="ready\n")
        signal = edit.node("write_stream", buffer=ready, stream="stdout")
        state = edit.node("parameter", name="state", ty="i32")
        byte = edit.node("parameter", name="byte", ty="i32")
        fold = edit.node("fold_file", path=edit.read(control), state=state, byte=byte,
                         initial=edit.integer(0), update=edit.read(state),
                         max_buffer_bytes=1, stdin_max_bytes=1)
        pause = edit.node("discard", value=fold)
        tail = ranged("tail", edit.binary("size_subtract", edit.read(extent), size(4)))
        publish = edit.node("save_bytes", buffer=tail, path=edit.read(destination))
        body = edit.node("block", statements=[head, remember, ready, marker, signal, pause, tail, publish])
        opener["body"] = body
        entry_block = edit.node("block", statements=[scope])
        entry = edit.node("function", name="two_ranges", params=[source, destination, control],
                          body=entry_block, returns="i32", result=edit.integer(0))
        edit.node(
            "requirement", statement="Read exact byte ranges and defer output through the second read",
            targets=[entry], retained=True, publish_output_on_success=destination, file_read_limits=[
                dict(parameter=source, max_bytes=range_limit),
                dict(parameter=source, max_bytes=argument_limit, scope="per_invocation"),
                dict(max_bytes=shared_limit, scope="per_invocation"),
            ],
        )
        edit.requests.append(dict(op="set_entry", entry=entry))
        edit.commit(self.compiler, self.graph)
        reply, result = call(self.compiler, self.graph, "build", {"output": self.binary.name})
        self.assertFalse(reply["isError"], result)
        return body, entry_block

    def run_paused(self, after_first_range, expected, data):
        with Popen([self.binary, self.source, self.destination, "-"], stdin=PIPE, stdout=PIPE, stderr=PIPE) as app:
            try:
                self.assertTrue(select([app.stdout], [], [], 5)[0])
                self.assertEqual(app.stdout.readline(), b"ready\n")
                self.assertEqual(self.destination.read_bytes(), b"previous")
                after_first_range()
                app.stdin.close()
                self.assertEqual(app.wait(timeout=5), expected, app.stderr.read())
            finally:
                if app.poll() is None:
                    app.kill()
        self.assertEqual(self.destination.read_bytes(), data)
        self.assertEqual(list(self.root.glob(".mizume-output.*")), [])

    def test_keeps_the_open_file_when_the_path_is_replaced(self):
        self.build()
        newer = self.root / "newer"
        with newer.open("wb") as file:
            file.write(b"HEAD")
            file.seek(self.offset)
            file.write(b"TAIL")
        self.run_paused(lambda: replace(newer, self.source), 0, b"tail")

    def test_a_truncated_open_input_discards_the_staged_output(self):
        self.build()

        def truncate():
            with self.source.open("r+b") as file:
                file.truncate(self.offset + 2)

        self.run_paused(truncate, 74, b"previous")

    def test_named_input_does_not_replace_closed_stdin(self):
        self.build()
        result = run(["/bin/sh", "-c", 'exec "$@" 0<&-', "close-stdin",
                      self.binary, self.source, self.destination, "-"],
                     capture_output=True, timeout=5)
        self.assertEqual((result.returncode, result.stdout), (74, b"ready\n"))
        self.assertEqual(self.destination.read_bytes(), b"previous")

    def test_checks_individual_argument_and_entry_budgets(self):
        for limits in ({"argument_limit": 7}, {"shared_limit": 7}):
            with self.subTest(limits=limits):
                self.build(**limits)
                self.run_paused(lambda: None, 65, b"previous")
                self.graph.unlink()
                self.binary.unlink()
        self.build(range_limit=3)
        rejected = run([self.binary, self.source, self.destination, "-"], input=b"",
                       capture_output=True, timeout=5)
        self.assertEqual((rejected.returncode, rejected.stdout), (65, b""))
        self.assertEqual(self.destination.read_bytes(), b"previous")

    def test_rejects_an_input_outside_the_scope_and_refuses_fifos(self):
        body, entry_block = self.build()
        nodes = json.loads(self.graph.read_bytes())["nodes"]
        inside = nodes[str(body)]
        outside = nodes[str(entry_block)]
        outside["statements"].extend(inside["statements"][-2:])
        del inside["statements"][-2:]
        reply, result = call(self.compiler, self.graph, "apply", dict(
            revision=1, edits=[
                dict(op="replace", id=body, node=inside),
                dict(op="replace", id=entry_block, node=outside),
            ],
        ))
        self.assertTrue(reply["isError"], result)
        self.assertIn("binding_out_of_scope", [diagnostic["code"] for diagnostic in result["diagnostics"]])
        self.source.unlink()
        mkfifo(self.source)
        refusal = run([self.binary, self.source, self.destination, "-"], input=b"",
                      capture_output=True, timeout=5)
        self.assertEqual(refusal.returncode, 74)
        self.assertEqual(self.destination.read_bytes(), b"previous")
