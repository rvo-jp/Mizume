"""Capture query results and row-group reads from the candidate's native ABI."""

import ctypes
import json
from pathlib import Path
import sys


if __name__ == "__main__":
    artifact, metrics_file, events_file = sys.argv[1:]
    native = ctypes.CDLL(artifact)
    query = native.query
    query.argtypes = (ctypes.c_int32, ctypes.c_int32)
    query.restype = ctypes.c_int32
    reads = 0
    cases = {}
    for file_number, size in enumerate(QUERIES):
        for ordinal in range(size):
            result = query(file_number, ordinal)
            if result < 0:
                raise ValueError(f"could not read file {file_number}, query {ordinal}")
            reads += result & 1
            cases[f"file_{file_number}_query_{ordinal}"] = [
                {"kind": "value", "channel": "matches", "value": result >> 1},
                {"kind": "end"},
            ]
    Path(metrics_file).write_text(json.dumps({"row_group_reads": reads}))
    Path(events_file).write_text(json.dumps({"queries": cases}))
