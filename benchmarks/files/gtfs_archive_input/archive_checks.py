"""Check the observed terminal, budget, and publication behavior of the scratch adapter."""

import json
import os
from pathlib import Path
import re
import struct
from subprocess import run
from tempfile import TemporaryDirectory
from warnings import catch_warnings, simplefilter
from zipfile import ZIP_DEFLATED, ZipFile


MEMBER = "stop_times.txt"
READS = re.compile(r"^archive_meter=(\d+)/(\d+)$")


def make_zip(path, items):
    with catch_warnings():
        simplefilter("ignore", UserWarning)
        with ZipFile(path, "w", ZIP_DEFLATED) as archive:
            for name, data in items:
                archive.writestr(name, data)
    return path


def change_crc(source, destination):
    with ZipFile(source) as archive:
        local = archive.getinfo(MEMBER).header_offset
        directory = archive.start_dir
    data = bytearray(source.read_bytes())
    checksum, = struct.unpack_from("<I", data, local + 14)
    assert checksum == struct.unpack_from("<I", data, directory + 16)[0]
    struct.pack_into("<I", data, local + 14, checksum ^ 1)
    struct.pack_into("<I", data, directory + 16, checksum ^ 1)
    destination.write_bytes(data)
    return destination


def invoke(program, arguments, *, limit=None, directory=None):
    env = dict(os.environ, MIZUME_EXPERIMENT_ARCHIVES="1", MIZUME_EXPERIMENT_METER_REPORT="1")
    if limit is not None:
        env["MIZUME_EXPERIMENT_COMPRESSED_READ_LIMIT"] = str(limit)
    result = run([program, *arguments], cwd=directory, env=env, capture_output=True, timeout=20)
    consumed, diagnostics = [], []
    for line in result.stderr.decode().splitlines():
        if match := READS.fullmatch(line):
            consumed.append(dict(read=int(match[1]), archive=int(match[2])))
        else:
            diagnostics.append(json.loads(line))
    return dict(status=result.returncode, output=result.stdout.decode(),
                consumed=consumed, diagnostics=diagnostics)


def check_comparison(program, archives, expected):
    def compare(left, right, limit=None):
        return invoke(program, ["--mode", "compare", left, right], limit=limit)

    observations = {}
    for name, pair in archives.items():
        result = compare(*pair)
        assert result["status"] == 0 and json.loads(result["output"]) == expected[name]
        assert not result["diagnostics"] and len(result["consumed"]) == 2
        observations[name] = result
    adjacent = observations["adjacent"]
    ceiling = max(source["read"] for source in adjacent["consumed"])
    exact = compare(*archives["adjacent"], ceiling)
    assert exact == adjacent
    observations["exact_compressed_read_limit"] = dict(limit=ceiling, **exact)
    for label, capacity in (("one_byte_under", ceiling - 1), ("zero_bytes", 0)):
        result = compare(*archives["adjacent"], capacity)
        assert result["status"] == 65 and not result["output"] and result["diagnostics"]
        assert result["consumed"] and max(entry["read"] for entry in result["consumed"]) <= capacity
        observations[label] = dict(limit=capacity, **result)
    with TemporaryDirectory(prefix="mizume-archive-validation-") as temporary:
        folder = Path(temporary)
        header = "trip_id,stop_sequence,stop_id,arrival_time,departure_time\n"
        rows = (header + "".join(f"1,{index},s,10:00:00,10:00:00\n" for index in range(220_000))).encode()
        valid = make_zip(folder / "valid.zip", [(MEMBER, rows)])
        invalid = make_zip(folder / "invalid-header.zip", [(MEMBER, rows.replace(b"trip_id", b"invalid", 1))])
        checksum = change_crc(valid, folder / "late-checksum.zip")
        early = change_crc(invalid, folder / "invalid-header-and-checksum.zip")
        missing = make_zip(folder / "missing.zip", [("irrelevant.txt", rows)])
        duplicate = make_zip(folder / "duplicate.zip", [(MEMBER, rows), (MEMBER, rows)])
        complete = compare(valid, valid)
        assert complete["status"] == 0 and json.loads(complete["output"])["matched"] == 220_000
        observations["normal_end"] = complete
        for label, archive in (("missing", missing), ("duplicate", duplicate),
                               ("late_checksum", checksum), ("early_header", early)):
            for side in ("before", "after"):
                pair = (archive, valid) if side == "before" else (valid, archive)
                action = compare(*pair)
                assert action["status"] == 65 and not action["output"] and action["diagnostics"]
                if label == "early_header":
                    assert action["diagnostics"] == [dict(error="invalid_header", side=side, record=1)]
                    assert all(opened["read"] * 4 < full["read"] for opened, full in
                               zip(action["consumed"], complete["consumed"], strict=True))
                observations[f"{label}_{side}"] = action
    return observations


def check_atomic_copy(program):
    with TemporaryDirectory(prefix="mizume-archive-output-") as temporary:
        directory = Path(temporary)
        rows = [f"row-{index}-payload\n".encode() for index in range(80_000)]
        left = make_zip(directory / "left.zip", [(MEMBER, b"".join(rows))])
        right = make_zip(directory / "right.zip", [(MEMBER, b"1\n0\n" * 40_000)])
        wrong = [change_crc(left, directory / "damaged-left.zip"),
                 change_crc(right, directory / "damaged-right.zip")]
        existing = directory / "destination"
        old = b"approved previous output"
        existing.write_bytes(old)
        observations = {}
        for side, pair in (("left", [wrong[0], right]), ("right", [left, wrong[1]])):
            for label, destination in (("file", existing), ("stdout", "-")):
                action = invoke(program, [*pair, destination], directory=directory)
                assert action["status"] == 65 and not action["output"] and action["diagnostics"]
                assert not list(directory.glob(".mizume-output.*"))
                assert existing.read_bytes() == old
                observations[f"{side}_{label}"] = action
        action = invoke(program, [left, right, existing], directory=directory)
        assert action["status"] == 0 and json.loads(action["output"]) == dict(kept=40_000, rows=80_000)
        assert not action["diagnostics"] and existing.read_bytes() == b"".join(rows[::2])
        observations["complete"] = action
        return observations
