"""Compare explicit process completion with direct PNG publication."""

from argparse import ArgumentParser
from functools import partial
from hashlib import sha256
import json
from pathlib import Path
import runpy
from shlex import quote
from subprocess import PIPE, Popen, run
from tempfile import TemporaryDirectory

from benchmarks.files.pmtiles_graph_directory.construction import SOURCE, baseline


def direct(selector, png, source, identifier, target, capture):
    with TemporaryDirectory(dir=target.parent) as directory:
        raw = Path(directory) / "raw.png"
        selected = capture([selector, source, raw, str(identifier)]).returncode
        if selected:
            return [selected, None]
        checked = capture([png, raw, target]).returncode
        return [0, checked]


def pipe_png(png, image, target, producer_status):
    with Popen(["sh", "-c", 'cat "$1" || exit $?; exit "$2"', "sh", image, str(producer_status)],
               stdout=PIPE) as stream:
        checked = run([png, "-", target], stdin=stream.stdout, capture_output=True, timeout=10)
        stream.stdout.close()
        return [stream.wait(timeout=10), checked.returncode]


def observe(selector, png, pmtiles, large, boston):
    with TemporaryDirectory(prefix="mizume-pmtiles-publication-") as temporary:
        work = Path(temporary)
        replay = work / "previous.py"
        replay.write_bytes(baseline(f"{SOURCE}/check_tiles.py"))
        previous = runpy.run_path(str(replay))
        capture, staged = previous["capture"], previous["publish"]
        direct_publish = partial(direct, capture=capture)
        target = work / "selected.png"
        old = b"previous publication"
        real = {}
        tiles = {}
        for label, archive, identifier, coordinates in (
            ("leaf", large, 349524, ("9", "511", "0")),
            ("root", boston, 121842, ("9", "154", "189")),
        ):
            official = capture([pmtiles, "tile", archive, *coordinates])
            assert official.returncode == 0 and official.stdout.startswith(b"\x89PNG\r\n\x1a\n"), official.stderr
            for publish in (staged, direct_publish):
                target.write_bytes(old)
                assert publish(selector, png, archive, identifier, target) == [0, 0]
                assert target.read_bytes() == official.stdout
            real[label] = dict(bytes=len(official.stdout), sha256=sha256(official.stdout).hexdigest())
            tiles[label] = official.stdout

        image = work / "valid.png"
        valid_png = tiles["root"]
        image.write_bytes(valid_png)
        producer = work / "produce-then-fail"
        producer.write_text('#!/bin/sh\ncat "$1" > "$2" || exit $?\nexit 41\n')
        producer.chmod(0o700)
        verifier = work / "verify-then-fail"
        verifier.write_text(f'#!/bin/sh\n{quote(str(png))} "$@" || exit $?\nexit 42\n')
        verifier.chmod(0o700)

        target.write_bytes(old)
        staged_upstream = staged(producer, png, image, 0, target)
        assert staged_upstream == [41, None] and target.read_bytes() == old
        direct_upstream = direct_publish(producer, png, image, 0, target)
        assert direct_upstream == [41, None] and target.read_bytes() == old

        staged_verifier = staged(selector, verifier, boston, 121842, target)
        assert staged_verifier == [0, 42] and target.read_bytes() == old
        direct_verifier = direct_publish(selector, verifier, boston, 121842, target)
        assert direct_verifier == [0, 42] and target.read_bytes() == valid_png

        target.write_bytes(old)
        stream_direct = pipe_png(png, image, target, 41)
        assert stream_direct == [41, 0] and target.read_bytes() == valid_png

        private_stream = {}
        for case, check, producer_status, expected in (
            ("upstream_failure", png, 41, [41, 0]),
            ("verifier_failure", verifier, 0, [0, 42]),
            ("success", png, 0, [0, 0]),
        ):
            target.write_bytes(old)
            with TemporaryDirectory(dir=target.parent) as directory:
                ready = Path(directory) / "ready.png"
                result = pipe_png(check, image, ready, producer_status)
                assert result == expected and ready.read_bytes() == valid_png
                assert target.read_bytes() == old
                if result == [0, 0]:
                    ready.replace(target)
            retained = result != [0, 0]
            assert target.read_bytes() == (old if retained else valid_png)
            private_stream[case] = {"exit_codes": result, "retained_previous": retained}

        assert set(work.iterdir()) == {replay, target, image, producer, verifier}
        return {
            "tools": {path.name: sha256(path.read_bytes()).hexdigest() for path in (selector, png, pmtiles)},
            "real_tiles_staged_and_direct": real,
            "upstream_failure": {
                "staged": {"exit_codes": staged_upstream, "retained_previous": True},
                "direct": {"exit_codes": direct_upstream, "retained_previous": True},
                "stream_to_destination": {"exit_codes": stream_direct, "retained_previous": False},
            },
            "verifier_failure": {
                "staged": {"exit_codes": staged_verifier, "retained_previous": True},
                "direct": {"exit_codes": direct_verifier, "retained_previous": False},
            },
            "stream_to_private_output": private_stream,
        }


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    for name in ("selector", "png", "pmtiles", "large", "boston"):
        parser.add_argument(name, type=lambda path: Path(path).resolve())
    print(json.dumps(observe(**vars(parser.parse_args())), indent=2))
