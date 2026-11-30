"""Check format metadata and EOF semantics with independently built WAVE fixtures."""

from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from benchmarks.files.components import publish_component
from benchmarks.files.stl_check import check_process
from benchmarks.files.wave_layout import controls, reference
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

            result = observe_stop_before_eof([executable, "-"], controls()["after_riff"], timeout=8)
            self.assertEqual((result.returncode, result.stdout, json.loads(result.stderr)),
                             (65, b"", {"error": "trailing_bytes"}))
