"""Exercise late header replacement and actual, bounded trailer length."""

import json
from pathlib import Path
from subprocess import PIPE, Popen, TimeoutExpired, run
from tempfile import TemporaryDirectory
import unittest
import wave

from benchmarks.files.components import publish_component
from benchmarks.files.test_wav_wrap import KEEP, restrict_file_size
from benchmarks.support import ROOT, call, regression_binary

COMPONENT = ROOT / "apps/wav-wrap-stream/wave-stream.component.json"


class WavWrapStreamTests(unittest.TestCase):
    def test_waits_for_eof_and_replaces_only_a_complete_recording(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            publish_component(regression_binary(), directory / "wave.spg.json", COMPONENT,
                              max_fold_buffer_bytes=7)
            program = directory / COMPONENT.parent.name
            output = directory / "output.wav"
            args = [program, "-", output, "1", "44100", "8"]
            pcm = b"\x85\x16\x83" * 13
            output.write_bytes(KEEP)
            with Popen(args, stdin=PIPE, stdout=PIPE, stderr=PIPE) as child:
                for index in range(0, len(pcm), 4):
                    child.stdin.write(pcm[index:index + 4])
                    child.stdin.flush()
                with self.assertRaises(TimeoutExpired):
                    child.wait(timeout=0.15)
                self.assertEqual(output.read_bytes(), KEEP)
                stdout, stderr = child.communicate(timeout=8)
                self.assertEqual((child.returncode, stdout, stderr), (0, b"", b""))
            with wave.open(str(output)) as result:
                self.assertEqual(result.getparams()[:4], (1, 1, 44100, len(pcm)))
                self.assertEqual(result.readframes(len(pcm) + 1), pcm)
            self.assertEqual(output.read_bytes()[44:], pcm + b"\x00")
            output.write_bytes(KEEP)
            failure = run([program, "-", output, "2", "44100", "16"], input=pcm,
                          timeout=8, capture_output=True)
            self.assertEqual((failure.returncode, json.loads(failure.stderr)),
                             (65, {"error": "partial_frame"}))
            self.assertEqual(output.read_bytes(), KEEP)

            failure = run(args, input=b"z", timeout=8, capture_output=True,
                          preexec_fn=lambda: restrict_file_size(45), restore_signals=False)
            self.assertEqual((failure.returncode, json.loads(failure.stderr)),
                             (74, {"error": "io_failed"}))
            self.assertEqual(output.read_bytes(), KEEP)
            self.assertFalse(list(directory.glob(".mizume-output.*")))

    def test_enforces_end_bytes_and_patch_values_before_replacing_output(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            compiler = regression_binary()
            graph = directory / "wave.spg.json"
            publish_component(compiler, graph, COMPONENT)
            snapshot = json.loads(graph.read_bytes())
            nodes = snapshot["nodes"]
            identifier, fold = next((int(i), n) for i, n in nodes.items() if n["kind"] == "fold_file")
            patch_value = nodes[str(fold["output"]["prefix_patch"][1]["value"])]
            read_identifier = patch_value["value"]
            bad_scope = dict(nodes[str(read_identifier)], binding=fold["block"]["binding"])
            result, response = call(compiler, graph, "apply", dict(revision=1,
                edits=[dict(op="replace", id=read_identifier, node=bad_scope)]))
            self.assertTrue(result["isError"], response)
            self.assertIn("binding_out_of_scope", {row["code"] for row in response["diagnostics"]})
            output = directory / "result.wav"
            for revision, budget, data, success in ((1, 45, b"z", False), (2, 46, b"zz", True)):
                body = dict(fold, output=dict(fold["output"], max_bytes=budget))
                result, response = call(compiler, graph, "apply", dict(revision=revision,
                    edits=[dict(op="replace", id=identifier, node=body)]))
                self.assertFalse(result["isError"], response)
                name = f"budget-{budget}"
                result, response = call(compiler, graph, "build", dict(output=name))
                self.assertFalse(result["isError"], response)
                output.write_bytes(KEEP)
                run_result = run([directory / name, "-", output, "1", "44100", "8"], input=data,
                                 timeout=8, capture_output=True)
                self.assertEqual(run_result.returncode, 0 if success else 65, run_result)
                self.assertEqual(output.read_bytes()[44:] if success else output.read_bytes(),
                                 data if success else KEEP)
            first = nodes[str(fold["output"]["prefix_patch"][0]["value"])]
            offset = nodes[str(first["left"])]["left"]
            result, response = call(compiler, graph, "apply", dict(revision=3,
                edits=[dict(op="replace", id=offset, node=dict(kind="size", value=1 << 32))]))
            self.assertFalse(result["isError"], response)
            result, response = call(compiler, graph, "build", dict(output="bad-header"))
            self.assertFalse(result["isError"], response)
            output.write_bytes(KEEP)
            run_result = run([directory / "bad-header", "-", output, "1", "44100", "8"], input=b"ab",
                             timeout=8, capture_output=True)
            self.assertEqual(run_result.returncode, 65, run_result)
            self.assertEqual(output.read_bytes(), KEEP)
            self.assertFalse(list(directory.glob(".mizume-output.*")))

            patch = fold["output"]["prefix_patch"]
            overshoot = dict(fold, output=dict(fold["output"], prefix_patch=[patch[0], dict(patch[1], offset=41)]))
            result, response = call(compiler, graph, "apply", dict(revision=4, edits=[
                dict(op="replace", id=identifier, node=overshoot),
                dict(op="replace", id=offset, node=dict(kind="size", value=36)),
            ]))
            self.assertFalse(result["isError"], response)
            result, response = call(compiler, graph, "build", dict(output="short-prefix"))
            self.assertFalse(result["isError"], response)
            run_result = run([directory / "short-prefix", "-", output, "1", "44100", "8"], input=b"ab",
                             timeout=8, capture_output=True)
            self.assertEqual(run_result.returncode, 65, run_result)
            self.assertEqual(output.read_bytes(), KEEP)
            self.assertFalse(list(directory.glob(".mizume-output.*")))

            suffix_value = snapshot["next_id"]
            for revision, suffix_offset, expected in ((5, 40, 0), (6, 41, 65)):
                body = dict(fold, output=dict(
                    fold["output"], copy_suffix=fold["output"]["copy_prefix"],
                    suffix_patch=[dict(patch[1], offset=suffix_offset, value=suffix_value)],
                ))
                edits = [dict(op="insert", node=dict(kind="size", value=2))] if revision == 5 else []
                edits.append(dict(op="replace", id=identifier, node=body))
                result, response = call(compiler, graph, "apply", dict(revision=revision, edits=edits))
                self.assertFalse(result["isError"], response)
                name = f"suffix-{suffix_offset}"
                result, response = call(compiler, graph, "build", dict(output=name))
                self.assertFalse(result["isError"], response)
                output.write_bytes(KEEP)
                run_result = run([directory / name, "-", output, "1", "44100", "8"], input=b"ab",
                                 timeout=8, capture_output=True)
                self.assertEqual(run_result.returncode, expected, run_result)
                if expected:
                    self.assertEqual(output.read_bytes(), KEEP)
                else:
                    data = output.read_bytes()
                    self.assertEqual(data[44:50], b"abRIFF")
                    self.assertEqual(int.from_bytes(data[4:8], "little"), 38)
                    self.assertEqual(int.from_bytes(data[50:54], "little"), 0)
                    self.assertEqual(int.from_bytes(data[86:90], "little"), 2)
                self.assertFalse(list(directory.glob(".mizume-output.*")))
