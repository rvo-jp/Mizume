"""Check format metadata and EOF semantics with independently built WAVE fixtures."""

from io import BytesIO
import json
from pathlib import Path
from struct import pack
from tempfile import TemporaryDirectory
import unittest

from benchmarks.files.components import publish_component
from benchmarks.files.stl_check import check_process
from benchmarks.files.wave_layout import PCM_GUID, chunk, controls, format_data, reference, riff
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
            ext_fmt = format_data(encoding=0xfffe, channels=3, align=9, byte_rate=432000, bits=24)
            ext_samples = chunk(b"data", extremes[:9])
            for declared, valid, mask, subtype, extra in (
                (22, 24, 0, PCM_GUID, b""),                      # unspecified speaker positions
                (23, 24, 7, PCM_GUID, b"x"),                     # extra extension byte and pad
                (22, 24, 5, PCM_GUID, b"xy"),                    # trailing format bytes beyond cbSize
                (21, 24, 7, PCM_GUID, b""),
                (23, 24, 7, PCM_GUID, b""),                      # declaration outside the chunk
                (22, 0, 7, PCM_GUID, b""),
                (22, 20, 7, PCM_GUID, b""),
                (22, 25, 7, PCM_GUID, b""),
                (22, 24, 7, PCM_GUID[:-1] + b"\x70", b""),
            ):
                extension = pack("<HHI", declared, valid, mask) + subtype + extra
                raw_ext = riff(chunk(b"fmt ", ext_fmt + extension) + ext_samples)
                status, metadata = reference(BytesIO(raw_ext))
                source.write_bytes(raw_ext)
                check_process(executable, [source], (status, metadata))
                check_process(executable, ["-"], (status, metadata), input=raw_ext)
                amplitudes = (0, {"peak": 5432}) if status == 0 else (status, metadata)
                check_process(executable, [*peak, "-"], amplitudes, input=raw_ext)
                speakers = (0, {"layout": "unspecified"}) if status == 0 else (status, metadata)
                check_process(executable, ["--mode", "speakers", "-"], speakers, input=raw_ext)

            six_channels = format_data(encoding=0xfffe, channels=6, align=18, byte_rate=864000, bits=24)
            for mask, layout in ((0x3f, "rear"), (0x60f, "side"), (0x1f, "unspecified")):
                extension = pack("<HHI", 22, 24, mask) + PCM_GUID
                raw_ext = riff(chunk(b"fmt ", six_channels + extension) + chunk(b"data", bytes(18)))
                source.write_bytes(raw_ext)
                check_process(executable, ["--mode", "speakers", source], (0, {"layout": layout}))
                check_process(executable, ["--mode", "speakers", "-"], (0, {"layout": layout}), input=raw_ext)
            limited = riff(chunk(b"fmt ", ext_fmt + bytes(23)) + ext_samples)
            check_process(executable, ["-"], (65, {"error": "unsupported_pcm"}), input=limited)
            extended_head = ext_fmt + pack("<HHI", 24, 24, 7) + PCM_GUID
            ext_tail = riff(chunk(b"fmt ", extended_head + b"xy") + ext_samples)
            truncated = ext_tail[:12 + 8 + len(extended_head) + 1]
            check_process(executable, [*peak, "-"], (65, {"error": "truncated_payload"}), input=truncated)
            result = observe_stop_before_eof([executable, *peak, "-"], raw + b"x", timeout=8)
            self.assertEqual((result.returncode, result.stdout, json.loads(result.stderr)),
                             (65, b"", {"error": "trailing_bytes"}))
