"""Compare file selection and test effects and data bounds of the isolated provider."""
from argparse import ArgumentParser
import gzip
from hashlib import file_digest, sha256
import json
from os import mkfifo
from pathlib import Path
from statistics import median
import struct
from subprocess import run
from tempfile import TemporaryDirectory

from benchmarks.native.native_process import measured


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def compare(args, root, archive, name, identifier, zxy):
    expected = run([args.pmtiles, "tile", archive, *map(str, zxy)], capture_output=True, check=True, timeout=10).stdout
    assert expected[:8] == b"\x89PNG\r\n\x1a\n"
    native_path, guest_path = root / "native.png", root / "guest.png"
    native = [args.native, archive, native_path, str(identifier)]
    guest = [args.host, args.module, "extract", archive, str(identifier)]
    run(native, check=True, timeout=10)
    wasmi = run(guest, check=True, capture_output=True, timeout=10)
    assert native_path.read_bytes() == wasmi.stdout == expected
    guest_path.write_bytes(wasmi.stdout)
    run([args.png, guest_path, root / "checked.png"], check=True, capture_output=True, timeout=10)
    assert (root / "checked.png").read_bytes() == expected
    fuel = int(wasmi.stderr.decode().strip().removeprefix("fuel="))

    trials = {"native": [], "wasmi": []}
    for index in range(12):
        for target in (("native", "wasmi") if index % 2 == 0 else ("wasmi", "native")):
            if target == "native":
                code, timing = measured(native, timeout=10)
            else:
                with guest_path.open("wb") as output:
                    code, timing = measured(guest, stdout=output, timeout=10)
            assert code == 0
            if index:
                trials[target].append({
                    "wall_ms": timing["wall_ns"] / 1_000_000,
                    "cpu_ms": 1000 * (timing["system_seconds"] + timing["user_seconds"]),
                    "rss": timing["max_rss_bytes"],
                })
    assert guest_path.read_bytes() == native_path.read_bytes() == expected
    return dict(
        sample=name, bytes=len(expected), sha256=sha256(expected).hexdigest(), fuel=fuel, trials=trials,
        medians={key: {metric: median(t[metric] for t in samples) for metric in samples[0]}
                 for key, samples in trials.items()},
    )


def boundaries(args, root):
    source = root / "member.gz"
    source.write_bytes(gzip.compress(b"AB", mtime=0))
    results = {}
    conditions = {
        "WITH_IMPORT": "provider has an import",
        "WITH_LOOP": "OutOfFuel",
        "INVALID_LENGTH": "invalid provider output size",
        "INVALID_ADDRESS": "OutOfBoundsAccess",
        "start": "DisallowedStartFn",
        "INVALID_WINDOW": "relative range leaves its section",
        "INVALID_SECTIONS": "provider changed the archive's declared sections",
    }
    for name, message in conditions.items():
        command = [args.host, args.rejected / (name + ".wasm")]
        operation = (
            ["extract", args.boston, "121842"] if name in ("INVALID_WINDOW", "INVALID_SECTIONS")
            else ["decode", source, "2"]
        )
        result = run([*command, *operation], capture_output=True, timeout=10)
        assert result.returncode != 0 and not result.stdout
        assert message in result.stderr.decode()
        results[name] = result.stderr.decode().strip()
    fifo = root / "pipe"
    mkfifo(fifo)
    for name, command in (
        ("module_fifo", [args.host, fifo, "decode", source, "2"]),
        ("input_fifo", [args.host, args.module, "decode", fifo, "2"]),
    ):
        result = run(command, capture_output=True, timeout=5)
        assert result.returncode != 0 and not result.stdout and b"regular file" in result.stderr
        results[name] = result.stderr.decode().strip()

    archive = args.large
    ranges = {}
    with archive.open("rb") as file:
        root_offset, root_length = struct.unpack_from("<QQ", file.read(127), 8)
        for label, offset, length in (("root", root_offset, root_length), ("leaf", 845782, 3328)):
            file.seek(offset)
            compressed = file.read(length)
            decoded = gzip.decompress(compressed)
            source.write_bytes(compressed)
            command = [args.host, args.module, "decode", source]
            result = run([*command, str(len(decoded))], check=True, capture_output=True, timeout=10)
            assert result.stdout == decoded
            rejected = run([*command, str(len(decoded) - 1)], capture_output=True, timeout=10)
            assert rejected.returncode != 0 and not rejected.stdout
            altered = compressed[:-8] + bytes([compressed[-8] ^ 1]) + compressed[-7:]
            source.write_bytes(altered)
            rejected = run([*command, str(len(decoded))], capture_output=True, timeout=10)
            assert rejected.returncode != 0 and not rejected.stdout
            ranges[label] = dict(
                size=len(decoded), sha256=sha256(decoded).hexdigest(),
                exact_fit=True, rejected_short=True, rejected_crc=True,
            )
    source.write_bytes(gzip.compress(bytes(128 * 1024), mtime=0))
    maximum = run([args.host, args.module, "decode", source, "131072"], check=True, capture_output=True, timeout=10)
    assert maximum.stdout == bytes(128 * 1024)
    return dict(
        rejected_providers=results, actual_directories=ranges,
        maximum_decode_fuel=int(maximum.stderr.decode().strip().removeprefix("fuel=")),
    )


def main():
    parser = ArgumentParser(description=__doc__)
    for name in ("host", "module", "rejected", "native", "png", "pmtiles", "large", "boston"):
        parser.add_argument(name, type=lambda path: Path(path).resolve())
    args = parser.parse_args()
    with TemporaryDirectory() as directory:
        root = Path(directory)
        result = dict(
            tools={name: dict(bytes=tool.stat().st_size, sha256=digest(tool))
                   for name, tool in (("wasmi", args.host), ("module", args.module), ("native", args.native))},
            boundary=boundaries(args, root),
            files=[
                compare(args, root, args.large, "large_leaf", 349524, (9, 511, 0)),
                compare(args, root, args.boston, "boston_root", 121842, (9, 154, 189)),
            ],
        )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
