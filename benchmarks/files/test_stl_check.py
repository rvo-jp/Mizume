"""Exercise real binary reads above the byte-buffer limit and across read windows."""

from io import BytesIO
import json
from pathlib import Path
from shutil import copyfile
from subprocess import PIPE, Popen, run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.files.components import publish_component
from benchmarks.files.stl_check import (
    COMPONENT, LIMIT, check_process, controls, facet, reference, signature, validate_controls,
)
from benchmarks.support import GraphEdits, ROOT, call, regression_binary


class BinaryStlTests(unittest.TestCase):
    def test_streams_valid_inputs_above_the_byte_buffer_limit(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            publish_component(regression_binary(), directory / "stl.spg.json", COMPONENT)
            executable = directory / "stl-check"
            validate_controls(directory, [executable])
            source = directory / "large.stl"
            count = 170_000
            source.write_bytes(signature(count) + facet() * count)
            with source.open("rb") as file:
                expected = reference(file)
            self.assertEqual(expected, (0, {"triangles": count}))
            check_process(executable, [source], expected)
            with source.open("rb") as file:
                check_process(executable, ["-"], expected, stdin=file)
            with source.open("wb") as file:
                file.truncate(LIMIT + 1)
            check_process(executable, [source], (65, {"error": "limit_reached"}))

    def test_retained_examples_run_with_seven_byte_read_windows(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            source = directory / COMPONENT.name
            copyfile(COMPONENT, source)
            copyfile(ROOT / "stdlib/io.spg.json", directory / "io.spg.json")
            executable = directory / "bounded"
            reply, result = call(regression_binary(), directory / "bounded.spg.json", "deliver", dict(
                revision=0, output=executable.name, max_fold_buffer_bytes=7,
                edits=[dict(op="assemble_component", component=source.name)]))
            self.assertFalse(reply["isError"], result)
            self.assertEqual(result["max_fold_buffer_bytes"], 7)
            for contents in controls().values():
                check_process(executable, ["-"], reference(BytesIO(contents)), input=contents)

    def test_block_fold_without_prefix_borrows_full_frames_and_one_eof_tail(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            graph = root / "frame.spg.json"
            compiler = regression_binary()
            g = GraphEdits()
            source = g.node("parameter", name="source", ty="path")
            state = g.node("parameter", name="state", ty="i32")
            view = g.node("parameter", name="block", ty="byte_view")
            length = g.node("size_low_i32", value=g.node("view_len", view=g.read(view)))
            update = g.binary("add", g.binary("multiply", g.read(state), g.integer(10)), length)
            fold = dict(kind="fold_file", path=g.read(source), stdin_max_bytes=8,
                        initial=g.integer(0), state=state, max_buffer_bytes=2,
                        block=dict(binding=view, width=3),
                        update=update, until=g.binary("equal", g.read(state), g.integer(33)))
            result = g.node(**fold)
            entry = g.function("block_lengths", [source], result)
            g.requests.append(dict(op="set_entry", entry=entry))
            g.commit(compiler, graph)
            executable = root / "frame"
            reply, evidence = call(compiler, graph, "build", dict(output=executable.name))
            self.assertFalse(reply["isError"], evidence)
            address = root / "source"
            for payload, code in ((b"", 0), (b"a", 1), (b"ABCD", 31)):
                address.write_bytes(payload)
                checked = run([executable, address], capture_output=True, timeout=8)
                self.assertEqual((checked.returncode, checked.stdout, checked.stderr), (code, b"", b""))

            with Popen([executable, "-"], stdin=PIPE, stdout=PIPE, stderr=PIPE) as process:
                process.stdin.write(b"three!")
                process.stdin.flush()
                try:
                    self.assertEqual(process.wait(timeout=8), 33)
                finally:
                    if process.poll() is None:
                        process.kill()
                self.assertEqual(process.communicate(), (b"", b""))

            before = graph.read_bytes()
            invalid = dict(fold, block=dict(binding=view, width=0))
            reply, error = call(compiler, graph, "apply", dict(
                revision=1, edits=[dict(op="replace", id=result, node=invalid)]))
            self.assertTrue(reply["isError"], error)
            self.assertIn("invalid_block_width", {issue["code"] for issue in error["diagnostics"]})
            self.assertEqual(graph.read_bytes(), before)
