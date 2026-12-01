"""Check WAVE generation against the format fields and an independent reader."""

import json
from pathlib import Path
from struct import pack, unpack_from
from subprocess import run
from tempfile import TemporaryDirectory
import unittest
import wave

from benchmarks.files.components import publish_component
from benchmarks.files.stl_export import limit_writes
from benchmarks.support import ROOT, regression_binary

COMPONENT = ROOT / "apps/wav-wrap/wrap.component.json"
KEEP = b"previous accepted content"
MAX_PCM = (8 << 20) - 44


class WavWrapTests(unittest.TestCase):
    def test_writes_exact_pcm_and_preserves_previous_output_after_failure(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            publish_component(regression_binary(), directory / "wrap.spg.json", COMPONENT)
            executable = directory / COMPONENT.parent.name
            raw, output = directory / "samples.raw", directory / "samples.wav"

            for width, channels, payload in (
                (1, 1, bytes([131, 253, 0])),
                (2, 2, pack("<hhhh", 113, -527, 32767, -32768)),
                (3, 1, bytes([253, 114, 128])),
                (4, 2, pack("<ii", -2147483648, 2147483647)),
                (4, 1, b""),
            ):
                with self.subTest(width=width, channels=channels):
                    raw.write_bytes(payload)
                    result = run([executable, raw, output, str(channels), "44100", str(8 * width)],
                                 capture_output=True, timeout=8)
                    self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))
                    with wave.open(str(output)) as reader:
                        self.assertEqual((reader.getnchannels(), reader.getsampwidth(), reader.getframerate()),
                                         (channels, width, 44100))
                        frames = len(payload) // (width * channels)
                        self.assertEqual(reader.getnframes(), frames)
                        self.assertEqual(reader.readframes(frames + 1), payload)
                    result_bytes = output.read_bytes()
                    self.assertEqual(unpack_from("<I", result_bytes, 4)[0], len(result_bytes) - 8)
                    self.assertEqual(unpack_from("<IHH", result_bytes, 28), (44100 * channels * width,
                                                                          channels * width, 8 * width))
                    self.assertEqual(unpack_from("<I", result_bytes, 40)[0], len(payload))
                    self.assertEqual(result_bytes[44 + len(payload):], bytes(len(payload) % 2))
                    self.assertEqual(raw.read_bytes(), payload)

            with raw.open("wb") as stream:
                stream.truncate(MAX_PCM)
            result = run([executable, raw, output, "1", "44100", "8"], capture_output=True, timeout=8)
            self.assertEqual((result.returncode, output.stat().st_size), (0, 8 << 20), result)
            with raw.open("ab") as stream:
                stream.write(b"x")
            output.write_bytes(KEEP)
            result = run([executable, raw, output, "1", "44100", "8"], capture_output=True, timeout=8)
            self.assertEqual(result.returncode, 65, result)
            self.assertEqual(output.read_bytes(), KEEP)

            raw.write_bytes(b"x")
            result = run([executable, raw, raw, "2", "44100", "16"], capture_output=True, timeout=8)
            self.assertEqual((result.returncode, result.stdout, json.loads(result.stderr)),
                             (65, b"", {"error": "partial_frame"}))
            self.assertEqual(raw.read_bytes(), b"x")

            raw.write_bytes(bytes(4096))
            result = run([executable, raw, output, "2", "44100", "16"], capture_output=True, timeout=8,
                         preexec_fn=limit_writes, restore_signals=False)
            self.assertEqual(result.returncode, 74, result)
            self.assertEqual(output.read_bytes(), KEEP)
            self.assertFalse(list(directory.glob(".mizume-output.*")))
