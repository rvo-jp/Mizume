"""Compare a same-file tile selection and protect the real destination across stages."""
from argparse import ArgumentParser
import hashlib
import json
from os import replace
from pathlib import Path
import struct
from subprocess import run
from tempfile import TemporaryDirectory


def capture(command):
    return run(command, capture_output=True, timeout=10)


def publish(selector, png, archive, identifier, target):
    with TemporaryDirectory(dir=target.parent) as directory:
        stage = Path(directory)
        raw = stage / "raw.png"
        ready = stage / "ready.png"
        selection = capture([selector, archive, raw, str(identifier)])
        if selection.returncode != 0:
            return [selection.returncode, None]
        verification = capture([png, raw, ready])
        if verification.returncode != 0:
            return [0, verification.returncode]
        replace(ready, target)
        return [0, 0]


def observe(arguments):
    successes = {}
    with TemporaryDirectory() as directory:
        root = Path(directory)
        destination = root / "selected.png"
        originals = (
            ("large_leaf", arguments.large, 349524, (9, 511, 0)),
            ("boston_root", arguments.boston, 121842, (9, 154, 189)),
        )
        for label, path, identifier, coordinates in originals:
            original = capture([arguments.pmtiles, "tile", path, *map(str, coordinates)])
            assert original.returncode == 0 and original.stdout[:8] == b"\x89PNG\r\n\x1a\n"
            result = publish(arguments.selector, arguments.png, path, identifier, destination)
            assert result == [0, 0]
            data = destination.read_bytes()
            assert data == original.stdout
            successes[label] = dict(
                bytes=len(data), sha256=hashlib.sha256(data).hexdigest(),
                tile_id=identifier, coordinates=coordinates, stage_exit_codes=result,
            )

        data = bytearray(arguments.boston.read_bytes())
        boston_sha256 = hashlib.sha256(data).hexdigest()
        assert boston_sha256 == "8e48cc0998f78e14419f97e97317f68e1c4c3fbe9b650471b9142271e1878821"
        root_offset, root_length = struct.unpack_from("<QQ", data, 8)
        tile_offset, tile_length = struct.unpack_from("<QQ", data, 56)
        assert tile_length == successes["boston_root"]["bytes"]
        assert hashlib.sha256(data[tile_offset:tile_offset + tile_length]).hexdigest() == successes["boston_root"]["sha256"]
        corrupted_crc = bytearray(data)
        corrupted_crc[root_offset + root_length - 8] ^= 1
        corrupted_tile = bytearray(data)
        corrupted_tile[tile_offset + tile_length - 1] ^= 1
        variants = (
            ("absent_tile", data, 121843, [67, None]),
            ("invalid_directory_crc", corrupted_crc, 121842, [65, None]),
            ("truncated_tile_section", data[:tile_offset + tile_length - 1], 121842, [65, None]),
            ("invalid_png_crc", corrupted_tile, 121842, [0, 65]),
        )
        failures = {}
        for label, payload, identifier, expected in variants:
            source = root / "variant.pmtiles"
            source.write_bytes(payload)
            destination.write_bytes(b"previous")
            result = publish(arguments.selector, arguments.png, source, identifier, destination)
            assert result == expected, (label, result)
            assert destination.read_bytes() == b"previous"
            failures[label] = dict(stage_exit_codes=result, retained_previous=True)
    version = capture([arguments.pmtiles, "version"])
    assert version.returncode == 0
    return dict(pmtiles_version=version.stdout.decode().strip(),
                boston_archive=dict(bytes=len(data), sha256=boston_sha256),
                success=successes, rejected=failures)


def main():
    parser = ArgumentParser(description=__doc__)
    for name in ("selector", "png", "pmtiles", "large", "boston"):
        parser.add_argument(name, type=lambda name: Path(name).resolve())
    arguments = parser.parse_args()
    print(json.dumps(observe(arguments), indent=2))


if __name__ == "__main__":
    main()
