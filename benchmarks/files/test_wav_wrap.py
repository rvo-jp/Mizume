"""Check WAVE generation against the format fields and an independent reader."""

import json
from pathlib import Path
import resource
import signal
from struct import pack, unpack_from
from subprocess import PIPE, Popen, TimeoutExpired, run
from tempfile import TemporaryDirectory
import unittest
import wave

from benchmarks.files.components import publish_component
from benchmarks.support import ROOT, call, observe_stop_before_eof, regression_binary

COMPONENT = ROOT / "apps/wav-wrap/wrap.component.json"
KEEP = b"previous accepted content"
MAX_PCM = (1 << 30) - 44


def restrict_file_size(limit):
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))


class WavWrapTests(unittest.TestCase):
    def test_writes_exact_pcm_and_preserves_previous_output_after_failure(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            compiler = regression_binary()
            publish_component(compiler, directory / "wrap.spg.json", COMPONENT,
                              max_fold_buffer_bytes=7)
            executable = directory / COMPONENT.parent.name
            raw, output = directory / "samples.raw", directory / "samples.wav"

            for width, channels, payload in (
                (1, 1, bytes([131, 253, 0])),
                (2, 2, pack("<hhhh", 113, -527, 32767, -32768)),
                (3, 1, bytes([253, 114, 128])),
                (4, 2, pack("<ii", -2147483648, 2147483647)),
                (4, 1, b""),
            ):
                raw.write_bytes(payload)
                args = [output, str(channels), "44100", str(8 * width), str(len(payload))]
                for source, options in ((raw, {}), ("-", {"input": payload})):
                    with self.subTest(width=width, channels=channels, source=source):
                        result = run([executable, source, *args], capture_output=True,
                                     timeout=8, **options)
                        self.assertEqual((result.returncode, result.stdout, result.stderr),
                                         (0, b"", b""), result)
                        with wave.open(str(output)) as reader:
                            self.assertEqual((reader.getnchannels(), reader.getsampwidth(),
                                              reader.getframerate()), (channels, width, 44100))
                            frames = len(payload) // (width * channels)
                            self.assertEqual(reader.getnframes(), frames)
                            self.assertEqual(reader.readframes(frames + 1), payload)
                        data = output.read_bytes()
                        self.assertEqual(unpack_from("<I", data, 4)[0], len(data) - 8)
                        self.assertEqual(unpack_from("<IHH", data, 28),
                                         (44100 * channels * width, channels * width, 8 * width))
                        self.assertEqual(unpack_from("<I", data, 40)[0], len(payload))
                        self.assertEqual(data[44 + len(payload):], bytes(len(payload) % 2))
                self.assertEqual(raw.read_bytes(), payload)

            pipe = [executable, "-", output, "1", "44100", "8", "3"]
            output.write_bytes(KEEP)
            with Popen(pipe, stdin=PIPE, stdout=PIPE, stderr=PIPE) as child:
                child.stdin.write(b"abc")
                child.stdin.flush()
                with self.assertRaises(TimeoutExpired):
                    child.wait(timeout=0.2)
                self.assertEqual(output.read_bytes(), KEEP)
                stdout, stderr = child.communicate(timeout=8)
                self.assertEqual((child.returncode, stdout, stderr), (0, b"", b""))
                self.assertEqual(output.read_bytes()[44:], b"abc\x00")

            output.write_bytes(KEEP)
            result = observe_stop_before_eof(pipe, b"abcd", timeout=8)
            self.assertEqual((result.returncode, result.stdout, json.loads(result.stderr)),
                             (65, b"", {"error": "input_size_mismatch"}))
            self.assertEqual(output.read_bytes(), KEEP)
            self.assertFalse(list(directory.glob(".mizume-output.*")))

            raw.write_bytes(b"x")
            result = run([executable, raw, raw, "2", "44100", "16", "1"],
                         capture_output=True, timeout=8)
            self.assertEqual((result.returncode, json.loads(result.stderr)),
                             (65, {"error": "partial_frame"}))
            self.assertEqual(raw.read_bytes(), b"x")

            invocation = [executable, raw, output, "1", "44100", "8", "1"]
            for limit in (1, 45):
                # Fail the header write or the odd-length pad write.
                result = run(invocation, capture_output=True, timeout=8,
                             preexec_fn=lambda: restrict_file_size(limit), restore_signals=False)
                self.assertEqual((result.returncode, json.loads(result.stderr)),
                                 (74, {"error": "io_failed"}))
                self.assertEqual(output.read_bytes(), KEEP)
                self.assertFalse(list(directory.glob(".mizume-output.*")))

    def test_surround_writes_each_sample_width_before_publishing_the_complete_file(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            publish_component(regression_binary(), directory / "wrap.spg.json", COMPONENT,
                              max_fold_buffer_bytes=7)
            executable = directory / COMPONENT.parent.name
            raw, output = directory / "surround.pcm", directory / "surround.wav"

            for width, layout, mask, rate in (
                (1, "rear", 0x3f, 96000),
                (2, "side", 0x60f, 48000),
                (3, "rear", 0x3f, 96000),
                (4, "side", 0x60f, 170000000),
            ):
                align = 6 * width
                payload = bytes(range(2 * align))
                raw.write_bytes(payload)
                for source, options in ((raw, {}), ("-", {"input": payload})):
                    with self.subTest(width=width, source=source):
                        result = run([executable, "--layout", layout, source, output,
                                      "6", str(rate), str(width * 8), str(len(payload))],
                                     capture_output=True, timeout=8, **options)
                        self.assertEqual((result.returncode, result.stdout, result.stderr),
                                         (0, b"", b""), result)
                        data = output.read_bytes()
                        self.assertEqual(unpack_from("<I4s4sI", data, 4),
                                         (len(data)-8, b"WAVE", b"fmt ", 40))
                        self.assertEqual(unpack_from("<HHIIHHHHI16s", data, 20),
                                         (65534, 6, rate, rate*align, align, width*8, 22, width*8, mask,
                                          bytes.fromhex("0100000000001000800000aa00389b71")))
                        self.assertEqual(unpack_from("<4sI", data, 60), (b"data", len(payload)))
                        with wave.open(str(output)) as decoder:
                            self.assertEqual(decoder.getparams()[:4], (6, width, rate, 2))
                            self.assertEqual(decoder.readframes(3), payload)

            pipe = [executable, "--layout", "side", "-", output, "6", "96000", "24", "18"]
            output.write_bytes(KEEP)
            payload = bytes(18)
            with Popen(pipe, stdin=PIPE, stdout=PIPE, stderr=PIPE) as child:
                child.stdin.write(payload)
                child.stdin.flush()
                with self.assertRaises(TimeoutExpired):
                    child.wait(timeout=0.2)
                self.assertEqual(output.read_bytes(), KEEP)
                stdout, stderr = child.communicate(timeout=8)
                self.assertEqual((child.returncode, stdout, stderr), (0, b"", b""))
                self.assertEqual(output.read_bytes()[68:], payload)
            output.write_bytes(KEEP)
            result = observe_stop_before_eof(pipe, payload + b"x", timeout=8)
            self.assertEqual((result.returncode, result.stdout, json.loads(result.stderr)),
                             (65, b"", {"error": "input_size_mismatch"}))
            self.assertEqual(output.read_bytes(), KEEP)
            self.assertFalse(list(directory.glob(".mizume-output.*")))

    def test_counts_both_affixes_against_the_output_budget(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            compiler = regression_binary()
            graph = directory / "wrap.spg.json"
            publish_component(compiler, graph, COMPONENT)
            snapshot = json.loads(graph.read_bytes())
            nodes = snapshot["nodes"]
            identifier, fold = next((int(i), n) for i, n in nodes.items() if n["kind"] == "fold_file")
            entry = nodes[str(snapshot["entry"])]
            for binding, diagnostic in ((entry["params"][0], "expected_byte_buffer"),
                                        (fold["block"]["binding"], "binding_out_of_scope")):
                invalid = dict(fold, output=dict(fold["output"], copy_prefix=binding))
                reply, evidence = call(compiler, graph, "apply", dict(revision=1,
                    edits=[dict(op="replace", id=identifier, node=invalid)]))
                self.assertTrue(reply["isError"], evidence)
                self.assertIn(diagnostic, {row["code"] for row in evidence["diagnostics"]})
            raw, output = directory / "samples.raw", directory / "samples.wav"
            raw.write_bytes(b"c")
            for revision, budget in enumerate((46, 45, 43), 1):
                smaller = dict(fold, output=dict(fold["output"], max_bytes=budget))
                reply, evidence = call(compiler, graph, "apply", dict(revision=revision,
                    edits=[dict(op="replace", id=identifier, node=smaller)]))
                self.assertFalse(reply["isError"], evidence)
                artifact = f"bounded-{budget}"
                reply, evidence = call(compiler, graph, "build", dict(output=artifact))
                self.assertFalse(reply["isError"], evidence)
                output.write_bytes(KEEP)
                result = run([directory / artifact, raw, output, "1", "48000", "8", "1"],
                             capture_output=True, timeout=8)
                if budget == 46:
                    self.assertEqual((result.returncode, result.stderr), (0, b""), result)
                    self.assertEqual(output.read_bytes()[44:], b"c\x00")
                else:
                    self.assertEqual((result.returncode, json.loads(result.stderr)),
                                     (65, {"error": "limit_reached"}))
                    self.assertEqual(output.read_bytes(), KEEP)
                self.assertFalse(list(directory.glob(".mizume-output.*")))

    def test_streams_beyond_the_owned_buffer_limit(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            publish_component(regression_binary(), directory / "wrap.spg.json", COMPONENT)
            executable = directory / COMPONENT.parent.name
            raw, output = directory / "samples.raw", directory / "samples.wav"
            with raw.open("wb") as stream:
                stream.truncate((8 << 20) + 1)
                stream.seek(-1, 2)
                stream.write(b"c")
            size = raw.stat().st_size
            result = run([executable, raw, output, "1", "44100", "8", str(size)],
                         capture_output=True, timeout=8)
            self.assertEqual((result.returncode, output.stat().st_size), (0, 45 + size), result)
            with output.open("rb") as wave_file:
                wave_file.seek(-2, 2)
                self.assertEqual(wave_file.read(), b"c\x00")

            output.write_bytes(KEEP)
            result = run([executable, raw, output, "1", "44100", "8", str(MAX_PCM + 1)],
                         capture_output=True, timeout=8)
            self.assertEqual((result.returncode, json.loads(result.stderr)),
                             (65, {"error": "invalid_pcm_format"}))
            self.assertEqual(output.read_bytes(), KEEP)
