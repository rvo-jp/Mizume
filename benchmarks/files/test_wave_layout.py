"""Check format metadata and EOF semantics with independently built WAVE fixtures."""

from io import BytesIO
import json
from pathlib import Path
from struct import pack
from tempfile import TemporaryDirectory
import unittest

from benchmarks.files.components import publish_component
from benchmarks.files.stl_check import check_process
from benchmarks.files.wave_layout import chunk, controls, format_data, reference, riff
from benchmarks.support import ROOT, observe_stop_before_eof, regression_binary


class WaveLayoutTests(unittest.TestCase):
    def test_checks_layout_across_read_windows_and_stops_on_a_trailing_byte(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            component = ROOT / "apps/wav-layout/wave.component.json"
            publish_component(regression_binary(), root / "wave.spg.json", component,
                              max_fold_buffer_bytes=7)
            executable = root / "wav-layout"
            source = root / "case.wav"
            for raw in controls().values():
                expected = reference(BytesIO(raw))
                source.write_bytes(raw)
                check_process(executable, [source], expected)
                check_process(executable, ["-"], expected, input=raw)

            unsigned_headers = (
                format_data(channels=1, rate=0x80000000, byte_rate=0x80000000, align=1, bits=8),
                format_data(channels=0x8000, rate=1, byte_rate=0x8000, align=0x8000, bits=8),
            )
            for header in unsigned_headers:
                raw = riff(chunk(b"fmt ", header) + chunk(b"data", b""))
                expected = reference(BytesIO(raw))
                self.assertEqual(expected[0], 0)
                check_process(executable, ["-"], expected, input=raw)

            result = observe_stop_before_eof([executable, "-"], controls()["after_riff"], timeout=8)
            self.assertEqual((result.returncode, result.stdout, json.loads(result.stderr)),
                             (65, b"", {"error": "trailing_bytes"}))

            # The maximum occurs in a non-final fragment. A later JUNK chunk contains
            # more extreme bytes, which must not be interpreted as PCM.
            first = pack("<hh", -1247, 25) + bytes(8196 - 4)
            last = pack("<hh", 71, -23)
            before_junk = chunk(b"fmt ", format_data()) + chunk(b"data", first + last)
            even_junk = chunk(b"JUNK", b"\x00\x80\x00\x80")
            odd_junk = chunk(b"LIST", b"x")
            raw = riff(before_junk + even_junk + odd_junk)
            source.write_bytes(raw)
            peak = ["--mode", "peak"]
            check_process(executable, [*peak, source], (0, {"peak": 1247}))
            check_process(executable, [*peak, "-"], (0, {"peak": 1247}), input=raw)
            check_process(executable, ["--mode", "layout", source], reference(BytesIO(raw)))
            check_process(executable, [*peak, "-"], (65, {"error": "missing_padding"}), input=raw[:-1])
            partial = riff(before_junk)[:-1]
            check_process(executable, [*peak, "-"], (65, {"error": "truncated_payload"}), input=partial)
            three = chunk(b"fmt ", format_data(channels=3, align=9, byte_rate=432000, bits=24))
            extremes = b"".join(value.to_bytes(3, "little", signed=True) for value in (1, -5432, 2, 3, 4, 5))
            three += chunk(b"data", bytes(8190) + extremes)
            check_process(executable, [*peak, "-"], (0, {"peak": 5432}), input=riff(three))
            result = observe_stop_before_eof([executable, *peak, "-"], raw + b"x", timeout=8)
            self.assertEqual((result.returncode, result.stdout, json.loads(result.stderr)),
                             (65, b"", {"error": "trailing_bytes"}))
