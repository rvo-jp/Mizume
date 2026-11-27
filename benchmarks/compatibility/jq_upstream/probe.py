"""Observe the exact canonical JSON of the published search cases."""

import ctypes
import json
from pathlib import Path
import sys


def canonical(value):
    def supported(item):
        if isinstance(item, list):
            return all(supported(child) for child in item)
        return item is None or type(item) in (int, str)

    if not supported(value):
        raise ValueError("the jq search fixtures support only integers, strings, null and arrays")
    return json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode("ascii")


def events(values):
    report = []
    for value in values:
        serialized = canonical(value)
        report.append(dict(kind="value", channel="json_length", value=len(serialized)))
        for index in range(0, len(serialized), 8):
            block = serialized[index:index + 8]
            report.append(dict(kind="value", channel="json_bytes",
                               value=int.from_bytes(block.ljust(8, b"\0"), "little", signed=True)))
    return [*report, dict(kind="end")]


def observe(artifact, inputs):
    native = ctypes.CDLL(str(artifact))
    execute = native.filter_json
    execute.argtypes = (ctypes.c_char_p, ctypes.c_size_t) * 2
    execute.restype = ctypes.c_int32
    output = Path("jq-output.jsonl")
    observations = {}
    for name, case in inputs.items():
        if output.exists():
            raise ValueError("unexpected jq output file")
        program, data = (case[key].encode("utf-8") for key in ("program", "input"))
        status = execute(program, len(program), data, len(data))
        if status:
            raise ValueError(f"jq returned {status} for {name}")
        observations[name] = [json.loads(line) for line in output.read_bytes().splitlines()]
        output.unlink()
    return observations


if __name__ == "__main__":
    artifact, report, manifests = map(Path, sys.argv[1:])
    observations = observe(artifact, json.loads(manifests.read_text()))
    result = {name: events(values) for name, values in observations.items()}
    report.write_text(json.dumps({"outputs": result}))
