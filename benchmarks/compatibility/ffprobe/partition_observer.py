#!/usr/bin/env python3
"""Translate raw ffprobe records for the one-stream sample to named intervals."""

from decimal import Decimal
import json
from pathlib import Path
from subprocess import check_output
import sys


def main():
    executable, report = sys.argv[1:]
    rows = json.loads(check_output([executable], timeout=5))["packets_and_frames"]
    views = {"frame": {"wav": []}, "packet": {"wav": []}}
    for row in rows:
        if row["stream_index"] != 0:
            raise ValueError("expected the single approved WAV stream")
        prefix = "" if "duration" in row else "pkt_"
        ticks, seconds = row[prefix + "duration"], row[prefix + "duration_time"]
        if "duration" in row and "pkt_duration" in row:
            if (ticks, seconds) != (row["pkt_duration"], row["pkt_duration_time"]):
                raise ValueError("overlapping names disagree")
        microseconds = Decimal(seconds) * 1_000_000
        if microseconds != microseconds.to_integral_value():
            raise ValueError("expected time to be reported to microsecond precision")
        views[row["type"]]["wav"].append(dict(start=row["pts"], ticks=ticks, microseconds=int(microseconds)))
    Path(report).write_text(json.dumps(views))


if __name__ == "__main__":
    main()
