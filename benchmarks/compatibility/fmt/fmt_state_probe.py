"""Observe the byte output of the native fmt adapters."""

import ctypes
import json
from pathlib import Path
import struct
import sys


CAPACITY = 32


def observe(artifact, symbols, inputs):
    library = ctypes.CDLL(str(artifact))
    observations = {}
    for symbol in symbols:
        render = getattr(library, symbol)
        render.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t)
        render.restype = ctypes.c_int32
        observations[symbol] = {}
        for name, case in inputs.items():
            if "bits" in case:
                data = struct.pack("=Q", int(case["bits"], 16))
            else:
                data = struct.pack("=d", float(case["value"]))
            output = ctypes.create_string_buffer(CAPACITY)
            size = render(output, CAPACITY, data, len(data))
            if not 0 <= size <= CAPACITY or any(output.raw[size:]):
                raise ValueError(f"invalid result from {symbol}/{name}")
            observations[symbol][name] = dict(trace=[{"kind": "end"}], state=list(output.raw[:size]))
    return observations


if __name__ == "__main__":
    artifact, manifest, output, inputs = map(Path, sys.argv[1:])
    views = observe(artifact, manifest.read_text().splitlines(), json.loads(inputs.read_text()))
    output.write_text(json.dumps(views, separators=(",", ":")))
