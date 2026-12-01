"""Compare an input spool with a backpatch in a private WAVE output."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
from subprocess import PIPE, Popen, TimeoutExpired, run
from tempfile import TemporaryDirectory

from benchmarks.files.wav_wrap import check_output, digest, prepare
from benchmarks.native.native_process import measured


def compare(commands, folder, raw, layout, rounds):
    destination = folder / "wrapped.wav"
    channels, rate, width, *_ = layout
    options = [destination, str(channels), str(rate), str(width * 8)]
    stats = {mode: [] for mode in commands}
    base = tuple(stats)
    for turn in range(-len(base), rounds):
        position = turn % len(base)
        for mode in base[position:] + base[:position]:
            destination.unlink(missing_ok=True)
            with Popen(["cat", raw], stdout=PIPE) as producer:
                try:
                    code, sample = measured([*commands[mode], "-", *options], stdin=producer.stdout)
                finally:
                    producer.stdout.close()
                producer.wait(timeout=10)
                if code or producer.returncode:
                    raise ValueError(f"{mode} failed to wrap the unknown-length input")
            check_output(destination, layout, raw.stat().st_size)
            sample["cpu_seconds"] = sample["user_seconds"] + sample["system_seconds"]
            if turn >= 0:
                stats[mode].append(sample)
    if len(list(folder.iterdir())) != 2:
        raise ValueError("temporary output remains after wrapping")
    summaries = {mode: {k: median(s[k] for s in samples) for k in samples[0]}
                 for mode, samples in stats.items()}
    return {"payload_bytes": raw.stat().st_size, "sha256": digest(destination),
            "medians": summaries, "trials": stats}


def verify_refusals(commands, folder):
    destination = folder / "preserved.wav"
    previous = b"previous accepted bytes"
    for command in commands.values():
        args = [*command, "-", destination, "2", "44100", "16"]
        destination.write_bytes(previous)
        with Popen(args, stdin=PIPE, stdout=PIPE, stderr=PIPE) as child:
            child.stdin.write(b"\x01\x00\x02")
            child.stdin.flush()
            try:
                child.wait(timeout=0.2)
            except TimeoutExpired:
                pass
            else:
                raise ValueError("the process completed before input EOF")
            if destination.read_bytes() != previous:
                raise ValueError("the old output changed before EOF")
            output, error = child.communicate(timeout=10)
            if (child.returncode, output, json.loads(error)) != (65, b"", {"error": "partial_frame"}):
                raise ValueError("did not report an incomplete frame")
        if destination.read_bytes() != previous or list(folder.iterdir()) != [destination]:
            raise ValueError("failure changed an output or left a staging file")

        odd = b"\x85\x10\xab"
        ok = run([*command, "-", destination, "1", "44100", "8"],
                 input=odd, capture_output=True, timeout=10)
        if (ok.returncode, ok.stdout, ok.stderr) != (0, b"", b""):
            raise ValueError(ok)
        check_output(destination, (1, 44100, 1, 3, sha256(odd).hexdigest()), 3)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("rust", type=Path)
    parser.add_argument("--mizume", type=Path)
    parser.add_argument("--input", action="append", nargs=3, required=True,
                        metavar=("WAVE", "SHA256", "REPETITIONS"))
    parser.add_argument("--rounds", type=int, default=9)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("give a positive round count")
    rust = args.rust.resolve()
    commands = {"spool": [rust, "--spool"], "backpatch": [rust, "--backpatch"]}
    if args.mizume is not None:
        commands["mizume"] = [args.mizume.resolve()]
    with TemporaryDirectory(prefix="mizume-wav-backpatch-") as temporary:
        root = Path(temporary)
        controls = root / "controls"
        controls.mkdir()
        verify_refusals(commands, controls)
        reports = {}
        for index, (source, pinned, repetitions) in enumerate(args.input):
            directory = root / f"case-{index}"
            directory.mkdir()
            raw = directory / "samples.raw"
            source = Path(source).resolve()
            count = int(repetitions)
            layout = prepare(source, pinned, count, raw)
            report = compare(commands, directory, raw, layout, args.rounds)
            label = f"{source.name} × {count}"
            if label in reports:
                raise ValueError(f"repeated input label {label!r}")
            reports[label] = {"upstream_sha256": pinned, "repetitions": count, **report}
        print(json.dumps(dict(artifact_sha256={mode: digest(argv[0]) for mode, argv in commands.items()},
                              rounds=args.rounds, cases=reports),
                         indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
