"""Independently check PNG chunk framing and checksum observations."""

from argparse import ArgumentParser
from io import BytesIO
import json
from pathlib import Path
from struct import pack, unpack
from subprocess import run
from tempfile import TemporaryDirectory
from zlib import compress, crc32

from benchmarks.files.components import publish_component
from benchmarks.files.stl_check import digest
from benchmarks.support import ROOT

SIGNATURE = b"\x89PNG\r\n\x1a\n"
COMPONENT = ROOT / "apps/png-chunks/png.component.json"
WINDOW = 32768


def reject(reason, chunk=None):
    return 65, {"error": reason, "chunk": chunk}


def reference(source):
    signature = source.read(8)
    if len(signature) < 8:
        return reject("truncated_signature")
    if signature != SIGNATURE:
        return reject("invalid_signature")
    chunks = idat_chunks = largest_payload = 0
    image_run_closed = palette_seen = False
    while True:
        ordinal = chunks + 1
        word = source.read(4)
        if not word:
            return reject("missing_iend", ordinal)
        if len(word) != 4:
            return reject("truncated_length", ordinal)
        length, = unpack(">I", word)
        if length > 0x7fffffff:
            return reject("invalid_length", ordinal)
        kind = source.read(4)
        if len(kind) != 4:
            return reject("truncated_type", ordinal)
        if not kind.isalpha() or not kind[2:3].isupper():
            return reject("invalid_type", ordinal)
        if (chunks == 0) != (kind == b"IHDR"):
            return reject("ihdr_order", ordinal)
        if kind == b"IHDR" and length != 13:
            return reject("ihdr_length", ordinal)
        if kind == b"PLTE" and (palette_seen or idat_chunks):
            return reject("plte_order", ordinal)
        if kind == b"IDAT" and image_run_closed:
            return reject("idat_order", ordinal)
        if kind == b"IEND" and (length or not idat_chunks):
            return reject("invalid_iend", ordinal)
        if kind not in {b"IHDR", b"PLTE", b"IDAT", b"IEND"} and kind[:1].isupper():
            return reject("unknown_critical_chunk", ordinal)
        remaining = length
        checksum = crc32(kind)
        while remaining:
            step = source.read(min(WINDOW, remaining))
            if not step:
                return reject("truncated_payload", ordinal)
            checksum = crc32(step, checksum)
            remaining -= len(step)
        trailer = source.read(4)
        if len(trailer) != 4:
            return reject("truncated_crc", ordinal)
        if unpack(">I", trailer)[0] != checksum:
            return reject("crc_mismatch", ordinal)
        chunks += 1
        largest_payload = max(largest_payload, length)
        if kind == b"IDAT":
            idat_chunks += 1
        elif idat_chunks:
            image_run_closed = True
        if kind == b"PLTE":
            palette_seen = True
        if kind == b"IEND":
            if source.read(1):
                return reject("trailing_bytes", ordinal)
            return 0, dict(chunks=chunks, idat_chunks=idat_chunks, largest_payload=largest_payload)


def record(kind, payload=b""):
    return pack(">I", len(payload)) + kind + payload + pack(">I", crc32(kind+payload))


def controls():
    ihdr = record(b"IHDR", pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
    idat = record(b"IDAT", compress(b"\0\xab"))
    private = record(b"vpAg", b"notes varying in length")
    iend = record(b"IEND")
    valid = SIGNATURE+ihdr+idat+iend
    return {
        "valid": valid,
        "private_ancillary": SIGNATURE+ihdr+private+idat+iend,
        "multiple_idat": SIGNATURE+ihdr+record(b"IDAT")+idat+iend,
        "empty": b"",
        "signature_cut": SIGNATURE[:-1],
        "signature_changed": bytes(8),
        "length_cut": SIGNATURE+ihdr[:3],
        "length_exceeds_png": SIGNATURE+pack(">I", 0x80000000),
        "type_cut": SIGNATURE+ihdr[:6],
        "type_reserved": SIGNATURE+record(b"IHdR", bytes(13)),
        "ihdr_not_first": SIGNATURE+idat,
        "ihdr_wrong_length": SIGNATURE+record(b"IHDR", b""),
        "ihdr_twice": SIGNATURE+ihdr+ihdr,
        "plte_out_of_order": SIGNATURE+ihdr+idat+record(b"PLTE", b"\0\0\0")+iend,
        "unknown_critical_chunk": SIGNATURE+ihdr+record(b"VpAg"),
        "payload_cut": SIGNATURE+ihdr[:20],
        "crc_cut": SIGNATURE+ihdr[:-1],
        "crc_changed": SIGNATURE+ihdr[:-1]+bytes([ihdr[-1] ^ 1])+idat+iend,
        "no_idat": SIGNATURE+ihdr+iend,
        "idat_split": SIGNATURE+ihdr+idat+private+idat+iend,
        "iend_payload": SIGNATURE+ihdr+idat+record(b"IEND", b"x"),
        "no_iend": SIGNATURE+ihdr+idat,
        "trailing": valid+b"x",
    }


def check(executable, source, expected, *, arguments=(), **options):
    result = run([executable, *arguments, source], capture_output=True, timeout=60, **options)
    status, expected_json = expected
    data, quiet = (result.stdout, result.stderr) if status == 0 else (result.stderr, result.stdout)
    assert result.returncode == status and not quiet and json.loads(data) == expected_json, (expected, result)
    return expected_json


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--suite", type=Path, required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    if digest(args.input) != args.sha256:
        parser.error("the input does not match the approved SHA-256")
    with TemporaryDirectory(prefix="mizume-png-chunks-") as temporary:
        directory = Path(temporary).resolve()
        receipt = publish_component(args.binary.resolve(strict=True), directory / "png.spg.json", COMPONENT)
        executable = directory / COMPONENT.parent.name
        controlled = {}
        path = directory / "case.png"
        for name, data in controls().items():
            expected = reference(BytesIO(data))
            path.write_bytes(data)
            controlled[name] = check(executable, path, expected)
            check(executable, "-", expected, input=data)
        suite = sorted(args.suite.glob("bas*.png"))
        if len(suite) != 15:
            parser.error("expected the 15 baseline PngSuite images in libpng")
        public = {}
        for path in suite + [args.input]:
            with path.open("rb") as source:
                expected = reference(source)
                assert expected[0] == 0, (path, expected)
                check(executable, path, expected)
                source.seek(0)
                check(executable, "-", expected, stdin=source)
            public[path.name] = dict(bytes=path.stat().st_size, sha256=digest(path), **expected[1])
        print(json.dumps(dict(native_cases=len(receipt["verified_requirements"]), controls=controlled,
                              inputs=public, executable_sha256=digest(executable)), indent=2))


if __name__ == "__main__":
    main()
