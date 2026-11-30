"""Protect deterministic span boundaries and PNG's final byte check."""

from io import BytesIO
import json
from pathlib import Path
from shutil import copyfile
from subprocess import run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.files.png_chunks import COMPONENT, check, controls, reference
from benchmarks.support import GraphEdits, ROOT, call, observe_stop_before_eof, regression_binary


class PngChunkTests(unittest.TestCase):
    def test_checks_chunk_boundaries_and_stops_before_stdin_eof_on_trailing_bytes(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            compiler = regression_binary()
            graph = directory / "png.spg.json"
            copyfile(COMPONENT, directory / COMPONENT.name)
            copyfile(ROOT / "stdlib/io.spg.json", directory / "io.spg.json")
            reply, evidence = call(compiler, graph, "deliver", dict(
                revision=0, output="narrow-windows", max_fold_buffer_bytes=7,
                edits=[dict(op="assemble_component", component=COMPONENT.name)]))
            self.assertFalse(reply["isError"], evidence)
            executable = directory / "narrow-windows"
            for content in controls().values():
                check(executable, "-", reference(BytesIO(content)), input=content)
            trailing = controls()["trailing"]
            code, payload = reference(BytesIO(trailing))
            result = observe_stop_before_eof([executable, "-"], trailing, timeout=8)
            self.assertEqual((result.returncode, result.stdout, json.loads(result.stderr)),
                             (code, b"", payload))

    def test_logical_fragments_keep_their_boundaries_across_windows_and_stdio(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            graph = root / "spans.spg.json"
            compiler = regression_binary()
            g = GraphEdits()
            path = g.node("parameter", name="path", ty="path")
            state = g.node("parameter", name="state", ty="i32")
            view = g.node("parameter", name="fragment", ty="byte_view")
            complete = g.node("parameter", name="complete", ty="bool")
            first = g.binary("equal", g.read(state), g.integer(0))
            width = g.node("if_value", returns="size", condition=first,
                           when_true=g.node("size", value=6), when_false=g.node("size", value=3))
            length = g.node("size_low_i32", value=g.node("view_len", view=g.read(view)))
            complete_bits = g.node("if_value", returns="i32", condition=g.read(complete),
                                   when_true=g.integer(5), when_false=g.integer(0))
            digit = g.binary("add", length, complete_bits)
            update = g.binary("add", g.binary("multiply", g.read(state), g.integer(10)), digit)
            initial = g.integer(0)
            status = g.node("let", name="status", ty="i32", value=g.integer(0))
            request = dict(bytes=width, fragment_bytes=4, complete=complete)
            fold = dict(kind="fold_file", path=g.read(path), initial=initial, state=state,
                        block=dict(binding=view, request=request), update=update,
                        max_buffer_bytes=32768, stdin_max_bytes=100, status=status)
            scan = g.node(**fold)
            result = g.node("let", name="result", ty="i32", value=scan)
            output = g.node("byte_buffer", name="report")
            append = g.node("append_json_line", buffer=output,
                            fields=[dict(name="trace", value=g.read(result))])
            display = g.node("write_stream", buffer=output, stream="stdout")
            body = g.node("block", statements=[status, result, output, append, display])
            entry = g.node("function", name="trace_spans", params=[path], body=body,
                           returns="i32", result=g.read(status))
            g.node("requirement", statement="An empty input keeps the initial trace",
                   targets=[entry], retained=True, exit_code=0, argv=["-"],
                   streams=dict(stdin=[], stdout='{"trace":0}\n', stderr=""))
            g.requests.append(dict(op="set_entry", entry=entry))
            g.commit(compiler, graph)

            source = root / "input"
            source.write_bytes(b"abcdefghij")
            revision = 1
            for window in (2, 25):
                executable = root / f"window-{window}"
                reply, evidence = call(compiler, graph, "deliver", dict(
                    revision=revision, edits=[], output=executable.name, max_fold_buffer_bytes=window))
                self.assertFalse(reply["isError"], evidence)
                revision = evidence["revision"]
                self.assertEqual(run([executable, source], capture_output=True, timeout=8).stdout,
                                 b'{"trace":4781}\n')
                self.assertEqual(run([executable, "-"], capture_output=True, timeout=8,
                                     input=source.read_bytes()).stdout, b'{"trace":4781}\n')

            before = graph.read_bytes()
            wrong = dict(fold, block=dict(binding=view, width=2, request=request))
            reply, diagnostic = call(compiler, graph, "apply", dict(
                revision=revision, edits=[dict(op="replace", id=scan, node=wrong)]))
            self.assertTrue(reply["isError"], diagnostic)
            self.assertIn("invalid_block_input", {item["code"] for item in diagnostic["diagnostics"]})
            self.assertEqual(graph.read_bytes(), before)

            width_node = json.loads(before)["nodes"][str(width)]
            tail = width_node["when_false"]
            reply, checked = call(compiler, graph, "deliver", dict(
                revision=revision, output="zero-width", edits=[
                    dict(op="replace", id=tail, node=dict(kind="size", value=0))]))
            self.assertFalse(reply["isError"], checked)
            executable = root / "zero-width"
            for data, code, trace in ((b"", 0, 0), (b"abcdef", 0, 47), (b"abcdefg", 65, 0)):
                observed = run([executable, "-"], capture_output=True, timeout=8, input=data)
                self.assertEqual((observed.returncode, json.loads(observed.stdout)),
                                 (code, dict(trace=trace)))
