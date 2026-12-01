"""Run the frozen WAVE format observations against Rust and binrw."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from struct import unpack_from
from subprocess import run

from benchmarks.support import ROOT


def format_chunk(wave):
    assert wave[:4] == b"RIFF" and wave[8:16] == b"WAVEfmt "
    length, = unpack_from("<I", wave, 16)
    return wave[20:20 + length]


def approved_checks():
    folder = ROOT / "benchmarks/files/wave_release"
    reader = json.loads((folder / "wav-layout.json").read_bytes())
    for edit in reader["plan_edits"]:
        example = edit.get("node", {})
        stream = example.get("streams", {})
        if example.get("argv", [])[:2] != ["--mode", "speakers"]:
            continue
        wave = bytes(example["files"]["setup"]["input.wav"])
        expected = None if example["exit_code"] else json.loads(stream["stdout"])["layout"]
        yield ("decode",), format_chunk(wave), expected

    writer = json.loads((folder / "wav-wrap.json").read_bytes())
    for edit in writer["plan_edits"]:
        example = edit.get("node", {})
        argv = example.get("argv", [])
        if argv[:1] != ["--layout"] or example["exit_code"] != 0:
            continue
        _, layout, _, _, count, rate, bits, _ = argv
        wave = bytes(example["files"]["expect"]["output"])
        yield ("encode", layout, count, rate, bits), None, format_chunk(wave)


def observe(binary, command, data=None):
    result = run([binary, *command], input=data, capture_output=True, timeout=10)
    if result.returncode:
        return None
    return result.stdout.decode().strip() if command[0] == "decode" else result.stdout


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("rust", type=Path)
    parser.add_argument("--swapped", type=Path, help="Build after exchanging Rear and Side discriminants")
    args = parser.parse_args()
    good = args.rust.resolve()
    cases = list(approved_checks())
    accepted = [observe(good, command, data) == expected for command, data, expected in cases]
    assert all(accepted), accepted
    summary = dict(checks=len(accepted), rust_sha256=sha256(good.read_bytes()).hexdigest())
    if args.swapped:
        wrong = args.swapped.resolve()
        failures = []
        for command, data, expected in cases:
            if observe(wrong, command, data) != expected:
                failures.append(command[0])
        assert failures == ["decode", "decode", "encode", "encode"], failures
        for layout in ("rear", "side"):
            packed = observe(wrong, ("encode", layout, "6", "96000", "24"))
            assert observe(wrong, ("decode",), packed) == layout
        summary.update(swapped_sha256=sha256(wrong.read_bytes()).hexdigest(),
                       rejected_by_independent_test=failures,
                       mutually_consistent_round_trips=2)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
