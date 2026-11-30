"""Check the bounds and borrowed updates of fixed and requested file blocks."""

import json
from pathlib import Path
from subprocess import PIPE, Popen, run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import GraphEdits, call, regression_binary


class BlockFoldTests(unittest.TestCase):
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

            snapshot = json.loads(before)
            path_read = snapshot["next_id"]
            with_output = dict(fold, output=dict(path=path_read, max_bytes=100, copy_input=True))
            reply, diagnostic = call(compiler, graph, "apply", dict(revision=revision, edits=[
                dict(op="insert", node=dict(kind="read", binding=path)),
                dict(op="replace", id=scan, node=with_output),
            ]))
            self.assertTrue(reply["isError"], diagnostic)
            self.assertIn("invalid_block_copy", {item["code"] for item in diagnostic["diagnostics"]})
            self.assertEqual(graph.read_bytes(), before)

            tail = snapshot["nodes"][str(width)]["when_false"]
            for bad_width in (0, 1 << 32):
                executable = root / f"invalid-{bad_width}"
                reply, checked = call(compiler, graph, "deliver", dict(
                    revision=revision, output=executable.name, edits=[
                        dict(op="replace", id=tail, node=dict(kind="size", value=bad_width))]))
                self.assertFalse(reply["isError"], checked)
                revision = checked["revision"]
                for data, code, trace in ((b"", 0, 0), (b"abcdef", 0, 47), (b"abcdefg", 65, 0)):
                    observed = run([executable, "-"], capture_output=True, timeout=8, input=data)
                    self.assertEqual((observed.returncode, json.loads(observed.stdout)),
                                     (code, dict(trace=trace)))
