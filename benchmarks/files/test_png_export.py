"""Verify that only the PNG bytes accepted at EOF can be published."""

from io import BytesIO
import json
import os
from pathlib import Path
from subprocess import PIPE, Popen, TimeoutExpired, run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.files.components import publish_component
from benchmarks.files.png_chunks import controls, reference, record
from benchmarks.files.stl_export import limit_writes
from benchmarks.support import ROOT, call, observe_stop_before_eof, regression_binary

COMPONENT = ROOT / "apps/png-export/export.component.json"
KEEP = b"previous accepted content"


class PngExportTests(unittest.TestCase):
    def test_publishes_checked_bytes_only_after_input_and_reporting_finish(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            publish_component(regression_binary(), directory / "export.spg.json", COMPONENT,
                              max_fold_buffer_bytes=7)
            executable = directory / COMPONENT.parent.name
            source = directory / "input.png"
            destination = directory / "output.png"
            cases = controls()
            for name, content in cases.items():
                source.write_bytes(content)
                status, report = reference(BytesIO(content))
                for argument, options in ((source, {}), ("-", {"input": content})):
                    with self.subTest(case=name, source=str(argument)):
                        destination.write_bytes(KEEP)
                        result = run([executable, argument, destination], capture_output=True,
                                     timeout=8, **options)
                        data, quiet = ((result.stdout, result.stderr) if status == 0
                                       else (result.stderr, result.stdout))
                        self.assertEqual((result.returncode, json.loads(data), quiet),
                                         (status, report, b""))
                        self.assertEqual(destination.read_bytes(), content if status == 0 else KEEP)
                        self.assertFalse(list(directory.glob(".mizume-output.*")))
                        self.assertEqual(source.read_bytes(), content)

            valid = cases["valid"]
            for name in ("valid", "trailing"):
                source.write_bytes(cases[name])
                result = run([executable, source, source], capture_output=True, timeout=8)
                self.assertEqual(result.returncode, reference(BytesIO(cases[name]))[0], result)
                self.assertEqual(source.read_bytes(), cases[name])
                self.assertFalse(list(directory.glob(".mizume-output.*")))

            destination.write_bytes(KEEP)
            with Popen([executable, "-", destination], stdin=PIPE, stdout=PIPE, stderr=PIPE) as child:
                try:
                    child.stdin.write(valid)
                    child.stdin.flush()
                    with self.assertRaises(TimeoutExpired):
                        child.wait(timeout=0.2)
                    self.assertEqual(destination.read_bytes(), KEEP)
                    output, errors = child.communicate(timeout=8)
                    self.assertEqual((child.returncode, json.loads(output), errors),
                                     (0, reference(BytesIO(valid))[1], b""))
                finally:
                    if child.poll() is None:
                        child.kill()
            self.assertEqual(destination.read_bytes(), valid)
            self.assertFalse(list(directory.glob(".mizume-output.*")))

            trailing = cases["trailing"]
            destination.write_bytes(KEEP)
            result = observe_stop_before_eof([executable, "-", destination], trailing, timeout=8)
            self.assertEqual((result.returncode, json.loads(result.stderr), result.stdout),
                             (*reference(BytesIO(trailing)), b""))
            self.assertEqual(destination.read_bytes(), KEEP)
            self.assertFalse(list(directory.glob(".mizume-output.*")))

            source.write_bytes(valid)
            read_fd, write_fd = os.pipe()
            os.close(read_fd)
            with os.fdopen(write_fd, "wb") as broken:
                result = run([executable, source, destination], stdout=broken, stderr=PIPE,
                             restore_signals=True, timeout=8)
            self.assertEqual(result.returncode, 74, result)
            self.assertEqual(destination.read_bytes(), KEEP)
            self.assertFalse(list(directory.glob(".mizume-output.*")))

            result = run([executable, directory / "absent.png", destination], capture_output=True,
                         timeout=8)
            self.assertEqual((result.returncode, result.stdout, result.stderr),
                             (74, b"", b'{"error":"io_failed"}\n'))
            self.assertEqual(destination.read_bytes(), KEEP)

            protected = directory / "protected"
            protected.mkdir()
            (protected / "keep").write_bytes(KEEP)
            result = run([executable, source, protected], capture_output=True, timeout=8)
            self.assertEqual((result.returncode, json.loads(result.stdout)),
                             (74, reference(BytesIO(valid))[1]))
            self.assertEqual((protected / "keep").read_bytes(), KEEP)
            self.assertFalse(list(directory.glob(".mizume-output.*")))

            private_chunk = record(b"vpAg", bytes(200))
            source.write_bytes(valid[:-12] + private_chunk + valid[-12:])
            result = run([executable, source, destination], capture_output=True, timeout=8,
                         preexec_fn=limit_writes, restore_signals=False)
            self.assertEqual((result.returncode, result.stdout, result.stderr),
                             (74, b"", b'{"error":"io_failed"}\n'))
            self.assertEqual(destination.read_bytes(), KEEP)
            self.assertFalse(list(directory.glob(".mizume-output.*")))

    def test_exact_output_limit_is_distinct_from_invalid_eof(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            compiler = regression_binary()
            graph = directory / "export.spg.json"
            publish_component(compiler, graph, COMPONENT)
            nodes = json.loads(graph.read_bytes())["nodes"]
            fold_id, fold = next((int(identifier), node) for identifier, node in nodes.items()
                                 if node["kind"] == "fold_file")
            data = controls()["valid"]
            source = directory / "input.png"
            source.write_bytes(data)
            destination = directory / "output.png"
            for revision, limit in enumerate((len(data), len(data) - 1), start=1):
                bounded = dict(fold, output=dict(fold["output"], max_bytes=limit))
                reply, result = call(compiler, graph, "apply", dict(
                    revision=revision, edits=[dict(op="replace", id=fold_id, node=bounded)]))
                self.assertFalse(reply["isError"], result)
                output = f"bounded-{revision}"
                reply, result = call(compiler, graph, "build", dict(output=output))
                self.assertFalse(reply["isError"], result)
                destination.write_bytes(KEEP)
                result = run([directory / output, source, destination], capture_output=True, timeout=8)
                if limit == len(data):
                    self.assertEqual((result.returncode, json.loads(result.stdout), result.stderr),
                                     (0, reference(BytesIO(data))[1], b""))
                    self.assertEqual(destination.read_bytes(), data)
                else:
                    self.assertEqual((result.returncode, result.stdout, result.stderr),
                                     (65, b"", b'{"error":"limit_reached"}\n'))
                    self.assertEqual(destination.read_bytes(), KEEP)
                self.assertFalse(list(directory.glob(".mizume-output.*")))
