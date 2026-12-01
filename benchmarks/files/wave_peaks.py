"""Check a Mizume stereo PCM16 peak detector on independently decoded WAVE data."""

from argparse import ArgumentParser
from contextlib import ExitStack
import ctypes
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from platform import system
from random import Random
from statistics import median
import struct
from subprocess import PIPE, Popen
from tempfile import TemporaryFile
from time import perf_counter_ns, process_time_ns
import wave

import numpy as np

from benchmarks.support import GraphEdits, call
from benchmarks.files.wave_layout import reference
from benchmarks.native.native_process import measured


MAX_FRAMES = 4 * 1024 * 1024


def construct(*, signed_samples=False):
    graph = GraphEdits()
    node, read, binary = graph.node, graph.read, graph.binary
    signed = graph.integer

    def size(value):
        return node("size", value=value)

    def block(*statements):
        return node("block", statements=statements)

    def choose(condition, yes, no):
        return node("if_value", returns="i32", condition=condition, when_true=yes, when_false=no)

    audio = node("parameter", name="pcm16_le_stereo", ty="byte_view")
    frames = node("parameter", name="frames", ty="size")
    peak = node("let", name="peak", ty="i32", value=signed(-1))
    bytes_present = node("view_len", view=read(audio))
    bytes_needed = binary("size_multiply", read(frames), size(4))
    enough = binary("size_equal", bytes_present, bytes_needed)
    limited = binary("size_less_than", read(frames), size(MAX_FRAMES + 1))
    shape = binary("and", enough, limited)

    index = node("parameter", name="frame", ty="size")

    def amplitude(name, lane):
        offset = binary("size_multiply", read(index), size(4))
        if lane:
            offset = binary("size_add", offset, size(lane))
        raw = node("view_word", view=read(audio), index=offset, format="u16_le", on_short=0)
        stored = node("let", name=name + "_bits", ty="i32", value=raw)
        if signed_samples:
            biased = binary("bit_xor", read(stored), signed(32768))
            sample = node("let", name=name + "_sample", ty="i32",
                          value=binary("subtract", biased, signed(32768)))
            negative = binary("less_than", read(sample), signed(0))
            magnitude = choose(negative, binary("subtract", signed(0), read(sample)), read(sample))
            locals = (stored, sample)
        else:
            low = binary("less_than", read(stored), signed(32768))
            magnitude = choose(low, read(stored), binary("subtract", signed(65536), read(stored)))
            locals = (stored,)
        value = node("let", name=name + "_amplitude", ty="i32", value=magnitude)
        return locals, value

    left_bits, left = amplitude("left", 0)
    right_bits, right = amplitude("right", 2)
    stronger = binary("less_than", read(left), read(right))
    strongest = node("let", name="frame_peak", ty="i32", value=choose(stronger, read(right), read(left)))
    increase = binary("less_than", read(peak), read(strongest))
    update = node("set", binding=peak, value=choose(increase, read(strongest), read(peak)))
    each = block(*left_bits, left, *right_bits, right, strongest, update)
    visit = node("for_range", index=index, start=size(0), end=read(frames), body=each)
    start = node("set", binding=peak, value=signed(0))
    check = node("if", condition=shape, then_block=block(start, visit), else_block=block())
    fn = node("function", name="peak", params=[audio, frames], returns="i32",
              body=block(peak, check), result=read(peak))
    export = node("c_export", function=fn, symbol="pcm16_stereo_peak",
                  signature=dict(params=["const_u8_bytes", "size"], returns="i32"))
    node("module", name="wave_peaks", functions=[fn], exports=[fn])

    def retained(statement, raw, frames, expected):
        node("requirement", statement=statement, targets=[export], retained=True,
             inputs=[list(raw), {"size": str(frames)}], expected_result=expected)

    retained("Empty audio has a zero peak", b"", 0, 0)
    retained("The most negative PCM16 sample has magnitude 32768", struct.pack("<hh", -32768, 1), 1, 32768)
    retained("The right channel can supply the maximum, including negative values",
             struct.pack("<hhhh", 1, -2000, 550, 50), 2, 2000)
    retained("A final partial frame is rejected", b"\x00\x01\x02", 1, -1)
    retained("Additional frames must be included in the declared extent", bytes(8), 1, -1)
    retained("Wrapped byte counts are rejected before any loads", b"", 2**62, -1)
    return graph


def build(compiler, directory, *, signed_samples=False):
    directory.mkdir()
    source = directory / "peaks.spg.json"
    construct(signed_samples=signed_samples).commit(compiler, source)
    name = "libpeaks.dylib" if system() == "Darwin" else "libpeaks.so"
    reply, receipt = call(compiler, source, "deliver",
                          dict(revision=1, edits=[], artifact="dylib", output=name, receipt="summary"))
    if reply["isError"]:
        raise ValueError(receipt)
    return receipt


def native_peak(path):
    function = ctypes.CDLL(str(path)).pcm16_stereo_peak
    function.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t]
    function.restype = ctypes.c_int32
    return function


def load_pcm(path):
    limit = MAX_FRAMES * 4 + 1024 * 1024
    with path.open("rb") as source:
        recorded = source.read(limit + 1)
    if len(recorded) > limit:
        raise ValueError("the WAVE exceeds the input limit")
    with wave.open(BytesIO(recorded), "rb") as reader:
        frames, rate = reader.getnframes(), reader.getframerate()
        if reader.getnchannels() != 2 or reader.getsampwidth() != 2 or not 0 < frames <= MAX_FRAMES:
            raise ValueError("expected bounded little-endian stereo PCM16")
        pcm = reader.readframes(frames)
    if len(pcm) != frames * 4:
        raise ValueError("declared frames were not present")
    return sha256(recorded).hexdigest(), frames, rate, pcm


def compare(source, libraries, trials, iterations, block):
    source_sha, frames, rate, pcm = load_pcm(source)
    data = np.frombuffer(pcm, np.uint8)
    absolute = np.abs(np.frombuffer(pcm, "<i2").astype(np.int32))
    expected = int(absolute.max())
    ranges = range(0, frames, block)
    windows = [int(absolute[i * 2:min(i + block, frames) * 2].max()) for i in ranges]
    order = list(libraries)
    random = Random(1927)
    observations = {name: dict(cpu=[], wall=[]) for name in order}
    for name, function in libraries.items():
        if function(data.ctypes.data, len(pcm), frames) != expected:
            raise ValueError(f"{name} differs from the full recording")
        actual = []
        for i in ranges:
            length = min(block, frames - i)
            actual.append(function(data.ctypes.data + i * 4, length * 4, length))
        if actual != windows:
            raise ValueError(f"{name} differs on a window")
    for _ in range(trials):
        random.shuffle(order)
        for name in order:
            call_peak = libraries[name]
            wall, cpu = perf_counter_ns(), process_time_ns()
            for _ in range(iterations):
                if call_peak(data.ctypes.data, len(pcm), frames) != expected:
                    raise ValueError(f"{name} returned different observations when timed")
            observations[name]["cpu"].append((process_time_ns() - cpu) / (iterations * frames))
            observations[name]["wall"].append((perf_counter_ns() - wall) / (iterations * frames))
    envelope = b"".join(struct.pack("<H", value) for value in windows)
    return dict(source_sha256=source_sha, frames=frames, rate=rate, peak=expected, windows=len(windows),
                envelope_sha256=sha256(envelope).hexdigest(), trials=trials, iterations=iterations, window_frames=block,
                cpu_medians_ns_per_frame={name: median(row["cpu"]) for name, row in observations.items()},
                wall_medians_ns_per_frame={name: median(row["wall"]) for name, row in observations.items()},
                samples_ns_per_frame=observations)


def compare_cli(source, programs, rounds):
    source_sha, frames, rate, pcm = load_pcm(source)
    peak = int(np.abs(np.frombuffer(pcm, "<i2").astype(np.int32)).max())
    with source.open("rb") as stream:
        status, layout = reference(stream)
        assert status == 0
    result = dict(source_sha256=source_sha, frames=frames, rate=rate, peak=peak)
    for mode, wanted in (("layout", layout), ("peak", {"peak": peak})):
        available = {name: program for name, program in programs.items() if name != "prior" or mode == "layout"}
        for via_pipe in (False, True):
            rows = {name: [] for name in available}
            order = list(available)
            for trial in range(rounds + 1):
                for name in order:
                    with ExitStack() as scope:
                        stdout = scope.enter_context(TemporaryFile())
                        stderr = scope.enter_context(TemporaryFile())
                        options = dict(stdout=stdout, stderr=stderr, timeout=45)
                        if via_pipe:
                            writer = scope.enter_context(Popen(["cat", source], stdout=PIPE))
                            options["stdin"] = writer.stdout
                        flags = ["--mode", "peak"] if mode == "peak" else []
                        command = [available[name], *flags, "-" if via_pipe else source]
                        try:
                            status, usage = measured(command, **options)
                            stdout.seek(0)
                            stderr.seek(0)
                            assert status == 0 and not stderr.read() and json.load(stdout) == wanted, (name, mode)
                            if via_pipe:
                                assert writer.wait(timeout=8) == 0
                        finally:
                            if via_pipe and writer.poll() is None:
                                writer.kill()
                    if trial:
                        rows[name].append(dict(cpu_seconds=usage["user_seconds"] + usage["system_seconds"],
                                               wall_seconds=usage["wall_ns"] / 1e9, rss_bytes=usage["max_rss_bytes"]))
                order = order[1:] + order[:1]
            medians = {name: {key: median(sample[key] for sample in samples) for key in samples[0]}
                       for name, samples in rows.items()}
            result[f"{mode}_{'pipe' if via_pipe else 'file'}"] = dict(medians=medians, trials=rows)
    return result


def main():
    parser = ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    compile = sub.add_parser("build")
    compile.add_argument("compiler", type=lambda arg: Path(arg).resolve(strict=True))
    compile.add_argument("directory", type=Path)
    compile.add_argument("--signed-samples", action="store_true")
    measure = sub.add_parser("compare")
    measure.add_argument("input", type=Path, nargs="+")
    measure.add_argument("--library", action="append", required=True, metavar="NAME=LIBRARY")
    measure.add_argument("--trials", type=int, default=11)
    measure.add_argument("--iterations", type=int, default=5)
    measure.add_argument("--block", type=int, default=2048)
    cli = sub.add_parser("compare-cli")
    cli.add_argument("input", type=Path, nargs="+")
    for name in ("mizume", "rust", "prior"):
        cli.add_argument("--" + name, type=lambda arg: Path(arg).resolve(strict=True), required=name != "prior")
    cli.add_argument("--trials", type=int, default=11)
    args = parser.parse_args()
    if args.command == "build":
        result = build(args.compiler, args.directory.resolve(), signed_samples=args.signed_samples)
    elif args.command == "compare-cli":
        if args.trials < 1:
            parser.error("use a positive trial count")
        programs = {"mizume": args.mizume, "rust": args.rust}
        if args.prior:
            programs["prior"] = args.prior
        result = {source.name: compare_cli(source, programs, args.trials) for source in args.input}
    else:
        if min(args.trials, args.iterations, args.block) < 1:
            parser.error("use positive numbers of trials, iterations, and frames per window")
        libraries = {}
        for entry in args.library:
            name, sep, path = entry.partition("=")
            if not name or not sep or not path or name in libraries:
                parser.error(f"expected a distinct NAME=LIBRARY, got {entry}")
            libraries[name] = native_peak(Path(path).resolve(strict=True))
        result = {source.name: compare(source, libraries, args.trials, args.iterations, args.block)
                  for source in args.input}
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
