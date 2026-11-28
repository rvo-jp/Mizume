"""Observe the final object-key order through a C ABI without knowing the sort mode."""

import ctypes
import json
from pathlib import Path
import sys


def observe(artifact, symbols, inputs):
    library = ctypes.CDLL(str(artifact))
    observations = {}
    for symbol in symbols:
        sort = getattr(library, symbol)
        sort.argtypes = (ctypes.c_char_p, ctypes.c_size_t)
        sort.restype = ctypes.c_int32
        views = {}
        for name, case in inputs.items():
            keys = case["keys"].encode("ascii")
            packed = sort(keys, len(keys))
            if packed < 0 or packed >> (len(keys) * 7):
                raise ValueError(f"invalid packed key order from {symbol}/{name}")
            result = [(packed >> (position * 7)) & 127 for position in reversed(range(len(keys)))]
            if sorted(result) != sorted(keys):
                raise ValueError(f"unexpected key set from {symbol}/{name}")
            views[name] = dict(trace=[dict(kind="end")], state=result)
        observations[symbol] = views
    return observations


if __name__ == "__main__":
    artifact, manifest, output, inputs = map(Path, sys.argv[1:])
    views = observe(artifact, manifest.read_text().splitlines(), json.loads(inputs.read_text()))
    output.write_text(json.dumps(views))
