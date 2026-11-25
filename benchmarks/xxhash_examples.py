"""Run the project's saved XXH32 examples against a supplied native library."""
import ctypes
import json
from pathlib import Path
import sys


def check(library, examples):
    lib = ctypes.CDLL(str(library.resolve()))
    rows = []
    for case in examples:
        function = getattr(lib, case["symbol"], None)
        if function is None:
            rows.append({"symbol":case["symbol"], "expected":case["expected"], "actual":None,
                         "passed":False, "error":"missing_symbol"})
            continue
        seeded = case["symbol"] == "XXH32"
        function.argtypes = [ctypes.c_void_p, ctypes.c_size_t] + ([ctypes.c_uint32] if seeded else [])
        function.restype = ctypes.c_uint32
        data = bytes(case["bytes"])
        value = function(data, len(data), *([case["seed"]] if seeded else []))
        rows.append({"symbol":case["symbol"], "expected":case["expected"], "actual":value,
                     "passed":value == case["expected"]})
    return rows

def oracle_examples(oracle, fixture_bytes, wrapper_seeds):
    cases = []
    payloads = {}
    for (length,offset,seed), expected in oracle.items():
        key = (length,offset)
        if key not in payloads:
            payloads[key] = bytes(fixture_bytes(length,offset))
        pair = dict(bytes=payloads[key], seed=seed, expected=expected & 0xffffffff)
        cases.append(dict(symbol="XXH32", **pair))
        cases.extend(dict(symbol=name, **pair) for name,default in wrapper_seeds.items() if seed==default)
    return cases


if __name__ == "__main__":
    rows = check(Path(sys.argv[1]), json.loads(Path(__file__).with_name("examples.json").read_bytes()))
    print(json.dumps(rows))
    sys.exit(0 if all(row["passed"] for row in rows) else 1)
