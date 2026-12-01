"""Exercise exact native PCM wrapping on pinned audio and compare streaming launch costs."""

import argparse
from hashlib import file_digest, sha256
import json
from pathlib import Path
from statistics import median
from struct import pack, unpack
from subprocess import PIPE, Popen
from tempfile import TemporaryDirectory
import wave

from benchmarks.files.components import publish_component
from benchmarks.native.native_process import measured
from benchmarks.support import ROOT


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def prepare(path, pinned, repetitions, raw):
    if repetitions < 1 or digest(path) != pinned:
        raise ValueError("require a positive repetition count and the approved input SHA-256")
    with wave.open(str(path)) as wave_reader, raw.open("wb") as destination:
        width = wave_reader.getsampwidth()
        channels = wave_reader.getnchannels()
        rate = wave_reader.getframerate()
        frames = wave_reader.getnframes()
        samples = wave_reader.readframes(frames)
        if len(samples) != frames * channels * width or len(samples) * repetitions > (1 << 30) - 44:
            raise ValueError("a complete basic PCM data chunk within the WAVE limit is required")
        sample_hash = sha256()
        for _ in range(repetitions):
            destination.write(samples)
            sample_hash.update(samples)
        return channels, rate, width, frames * repetitions, sample_hash.hexdigest()


def check_output(path, layout, size):
    channels, rate, width, frames, samples_sha = layout
    padding = size % 2
    with path.open("rb") as stream:
        header = stream.read(44)
        align = channels * width
        expected = (b"RIFF", 36 + size + padding, b"WAVE", b"fmt ", 16, 1, channels,
                    rate, rate * align, align, width * 8, b"data", size)
        if unpack("<4sI4s4sIHHIIHH4sI", header) != expected:
            raise ValueError("wrong output WAVE header")
        if padding:
            stream.seek(-1, 2)
            if stream.read(1) != b"\x00":
                raise ValueError("wrong output WAVE pad")
    if path.stat().st_size != 44 + size + padding:
        raise ValueError("wrong output file length")
    with wave.open(str(path)) as reader:
        actual = (reader.getnchannels(), reader.getframerate(), reader.getsampwidth(), reader.getnframes())
        if actual != layout[:4]:
            raise ValueError(f"wrong decoded parameters {actual}")
        decoded = sha256()
        for block in iter(lambda: reader.readframes(32768), b""):
            decoded.update(block)
        if decoded.hexdigest() != samples_sha:
            raise ValueError("decoded PCM differs from the source")


def run_trial(tool, source, destination, layout, mode, diagnostic):
    channels, rate, width, *_ = layout
    size = source.stat().st_size
    args = [destination, str(channels), str(rate), str(width * 8), str(size)]
    destination.unlink(missing_ok=True)
    with diagnostic.open("wb") as errors:
        if mode == "file":
            code, metrics = measured([*tool, source, *args], stderr=errors)
        else:
            with Popen(["cat", source], stdout=PIPE) as producer:
                try:
                    code, metrics = measured([*tool, "-", *args], stdin=producer.stdout, stderr=errors)
                finally:
                    producer.stdout.close()
                producer.wait(timeout=10)
                if producer.returncode != 0:
                    raise ValueError("PCM producer failed")
    if code != 0 or diagnostic.stat().st_size:
        raise ValueError(f"{tool} returned {code}: {diagnostic.read_bytes()!r}")
    check_output(destination, layout, size)
    metrics["cpu_seconds"] = metrics["user_seconds"] + metrics["system_seconds"]
    return metrics


def compare(tools, raw, destination, layout, rounds, diagnostic):
    modes = {}
    for mode in ("file", "pipe"):
        trials = {tool: [] for tool in tools}
        base_order = tuple(tools)
        for index in range(-len(tools), rounds):
            start = index % len(tools)
            order = base_order[start:] + base_order[:start]
            for tool in order:
                stats = run_trial(tools[tool], raw, destination, layout, mode, diagnostic)
                if index >= 0:
                    trials[tool].append(stats)
        summary = {tool: {key: median(row[key] for row in rows) for key in rows[0]}
                   for tool, rows in trials.items()}
        modes[mode] = {"medians": summary, "trials": trials}
    return {"raw_bytes": raw.stat().st_size, "channels": layout[0], "sample_rate": layout[1],
            "bits_per_sample": layout[2] * 8, "frames": layout[3], "raw_sha256": layout[4],
            "output_sha256": digest(destination), "modes": modes}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--rust", required=True, type=Path)
    parser.add_argument("--input", action="append", nargs=3, required=True,
                        metavar=("WAVE", "SHA256", "REPETITIONS"))
    parser.add_argument("--rounds", type=int, default=9)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("give a positive round count")
    component = ROOT / "apps/wav-wrap/wrap.component.json"
    with TemporaryDirectory(prefix="mizume-wav-wrap-") as temporary:
        directory = Path(temporary).resolve()
        receipt = publish_component(args.binary.resolve(), directory / "wrap.spg.json", component)
        tools = {
            "mizume": [directory / "wav-wrap"],
            "rust": [args.rust.resolve()],
            "rust_buffered": [args.rust.resolve(), "--buffered"],
        }
        result = {
            "component_sha256": digest(component), "compiler_sha256": digest(args.binary),
            "artifact_sha256": {tool: digest(command[0]) for tool, command in tools.items()},
            "verified": len(receipt["verified_requirements"]), "rounds": args.rounds, "cases": {},
        }
        for given, pinned, repetitions in args.input:
            path = Path(given).resolve()
            count = int(repetitions)
            raw = directory / "samples.pcm"
            layout = prepare(path, pinned, count, raw)
            comparison = compare(tools, raw, directory / "result.wav", layout, args.rounds,
                                 directory / "stderr")
            label = f"{path.name} × {count}"
            if label in result["cases"]:
                raise ValueError(f"repeated input label {label!r}")
            result["cases"][label] = {"upstream_sha256": pinned, "repetitions": count, **comparison}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
