"""Compare exact-byte WAVE publication using a preapproved SHA-256."""
import hashlib
from io import BytesIO
import json
from pathlib import Path
import shutil
from statistics import median
import struct
import subprocess
import sys
import tempfile
import time
import wave

ARCHIVE = Path(__file__).resolve().parent


def run(work, *args, expected=0):
    result = subprocess.run(args, cwd=work, capture_output=True, timeout=120)
    assert result.returncode == expected, (args, result)
    return result


def waveform(pcm):
    output = BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        wav.writeframes(pcm)
    return output.getvalue()


def compare(work, repo, recording, compiler, wrap, export, rust):
    for source in (repo / "mizume/stdlib").glob("*.json"):
        shutil.copyfile(source, work / source.name)
    component = "exact-wave.component.json"
    shutil.copyfile(ARCHIVE / component, work / component)
    graph = work / "study.spg.json"
    edits = [{"op": "assemble_component", "component": component}]
    run(work, compiler, "call", graph, "apply", json.dumps({"revision": 0, "edits": edits}))
    run(work, compiler, "call", graph, "build", '{"revision":1,"output":"checked"}')
    mizume = work / "checked"

    source, intermediate, output = [work / name for name in ("source", "stage", "published")]
    old_samples = struct.pack("<hh", 32767, -32768)
    new_samples = struct.pack("<hh", -32768, 32767)
    approval = hashlib.sha256(waveform(old_samples)).hexdigest()
    source.write_bytes(new_samples)
    output.write_bytes(b"prior")
    for executable in (mizume, rust):
        result = run(work, executable, source, approval, output, expected=65)
        assert output.read_bytes() == b"prior" and result.stderr == b'{"error":"sha256_mismatch"}\n'

    with wave.open(str(recording), "rb") as wav:
        assert wav.getnchannels() == 2 and wav.getsampwidth() == 2
        pcm = wav.readframes(wav.getnframes())
    for repetitions in (1, 4):
        audio = pcm * repetitions
        source.write_bytes(audio)
        expected = waveform(audio)
        approval = hashlib.sha256(expected).hexdigest()
        single = [(mizume, source, approval, output)]
        copied = [(wrap, source, intermediate, "2", "44100", "16", "auto"),
                  (export, intermediate, output, approval)]
        rust_single = [(rust, source, approval, output)]
        procedures = [single, copied, rust_single]
        samples = [[], [], []]
        for trial in range(13):
            order = list(range(3))
            for index in order[trial % 3:] + order[:trial % 3]:
                start = time.perf_counter_ns()
                for execution in procedures[index]:
                    result = run(work, *execution)
                    assert not result.stderr
                elapsed = (time.perf_counter_ns() - start) / 1e6
                if trial >= 2:
                    samples[index].append(elapsed)
                assert output.read_bytes() == expected
        print(json.dumps({"bytes": len(expected), "samples": 11,
            "mizume_ms": round(median(samples[0]), 3),
            "mizume_two_processes_ms": round(median(samples[1]), 3),
            "rust_ms": round(median(samples[2]), 3)}), flush=True)


with tempfile.TemporaryDirectory(prefix="mizume-exact-output-") as directory:
    compare(Path(directory), *(Path(value).resolve() for value in sys.argv[1:]))
