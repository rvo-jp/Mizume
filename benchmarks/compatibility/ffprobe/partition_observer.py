#!/usr/bin/env python3
"""Capture the candidate's JSON bytes as the output of the named WAV case."""

from pathlib import Path
from subprocess import check_output
import sys


if __name__ == "__main__":
    executable, report = sys.argv[1:]
    raw = check_output([executable], timeout=5)
    Path(report).write_bytes(b'{"wav":' + raw + b"}")
