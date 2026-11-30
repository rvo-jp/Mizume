"""Keep portable benchmark deadlines distinct from native program results."""

from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import sleep
import unittest

from benchmarks.support import capture_process, run


class ProcessCaptureTests(unittest.TestCase):
    def test_retains_bytes_and_the_existing_text_behavior(self):
        command = [sys.executable, "-c", (
            "import sys; "
            "sys.stdout.buffer.write(sys.stdin.buffer.read()); "
            "sys.stderr.buffer.write(bytes([255, 13, 10]))"
        )]
        code, stdout, stderr, _ = capture_process(command, None, 5, data=b"data\x00\xff")
        self.assertEqual((code, stdout, stderr), (0, b"data\x00\xff", b"\xff\r\n"))
        code, stdout, stderr, _ = run(command, None, 5, input_text="data")
        self.assertEqual((code, stdout, stderr), (0, "data", "\ufffd\n"))

    def test_deadline_stops_descendants_and_keeps_partial_output(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            parent = """
import subprocess,sys,time
subprocess.Popen([sys.executable, "-c",
    "from pathlib import Path; import time; time.sleep(2); Path('later').touch()"])
sys.stdout.buffer.write(b'one complete line\\nlast fragment')
sys.stdout.buffer.flush()
time.sleep(6)
"""
            code, stdout, stderr, _ = capture_process([sys.executable, "-c", parent], root, 1)
            self.assertIsNone(code)
            self.assertEqual(stdout, b"one complete line\nlast fragment")
            self.assertEqual(stderr, b"")
            sleep(1.5)
            self.assertFalse((root / "later").exists())
