"""Observe SQLite write results and rows through a released C API."""

from contextlib import closing
import ctypes
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory


def observe(artifact, symbols, inputs):
    library = ctypes.CDLL(str(artifact))
    output = {}
    previous = Path.cwd()
    for symbol in symbols:
        entry = getattr(library, symbol)
        entry.argtypes = (ctypes.c_char_p, ctypes.c_size_t)
        entry.restype = ctypes.c_int32
        cases = {}
        for name, args in inputs.items():
            keys = [int(key) for key in args["keys"]]
            encoded = bytes([int(args["seeded"]), *keys])
            with TemporaryDirectory(dir=previous) as temporary:
                os.chdir(temporary)
                try:
                    packed = entry(encoded, len(encoded))
                    if packed < 0 or packed >> (8 * len(keys)):
                        raise ValueError(f"invalid result from {symbol}/{name}")
                    with closing(sqlite3.connect("file:jobs.sqlite?mode=ro", uri=True)) as reader:
                        rows = [key for key, in reader.execute("SELECT id FROM jobs ORDER BY id")]
                finally:
                    os.chdir(previous)
            trace = [
                dict(kind="value", channel="status", value=(packed >> (8 * index)) & 255)
                for index in range(len(keys))
            ]
            cases[name] = dict(trace=[*trace, dict(kind="end")], state=rows)
        output[symbol] = cases
    return output


if __name__ == "__main__":
    artifact, manifest, output, inputs = map(Path, sys.argv[1:])
    views = observe(artifact, manifest.read_text().splitlines(), json.loads(inputs.read_text()))
    output.write_text(json.dumps(views))
