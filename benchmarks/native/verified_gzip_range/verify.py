"""Check a borrowed gzip-to-seekable adapter on both public release archives."""

from argparse import ArgumentParser
from ctypes import CDLL, POINTER, c_int32, c_size_t, c_uint8, c_void_p
import errno
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path

ASSET_SHA = {
    "mizume-0.3.0-source.tar.gz": "b6d82d52c7aa078dddd2f6851c66dfe72f7fae78bc9200e391c91da95d1d99d4",
    "mizume-0.4.0-source.tar.gz": "22160e2cbdd65f353c610ed2291f25d2038aca4e57d9d7f0218eabcedaa820a8",
}


def verify(binary, assets, *, closed_stdin=False):
    library = CDLL(str(binary))
    abi = {
        "open": ([POINTER(c_uint8), c_size_t, c_size_t], c_void_p),
        "extent": ([c_void_p], c_size_t), "status": ([c_void_p], c_int32),
        "read_at": ([c_void_p, c_size_t, POINTER(c_uint8), c_size_t], c_int32),
        "close": ([c_void_p], c_int32),
    }
    functions = {}
    for name, (args, result) in abi.items():
        functions[name] = function = getattr(library, "verified_gzip_" + name)
        function.argtypes, function.restype = args, result

    if closed_stdin:
        os.close(0)

    def check(data, limit, expected):
        borrowed = (c_uint8 * len(data)).from_buffer_copy(data)
        archive = functions["open"](borrowed, len(data), limit)
        assert archive
        del borrowed
        try:
            if closed_stdin:
                try:
                    os.fstat(0)
                except OSError as error:
                    assert error.errno == errno.EBADF
                else:
                    raise AssertionError("temporary spool occupied a standard stream")
            assert functions["status"](archive) == (0 if expected is not None else 65)
            if expected is None:
                assert functions["extent"](archive) == 0
                assert functions["read_at"](archive, 0, None, 0) == 65
                return
            length = len(expected)
            assert functions["extent"](archive) == length
            assembled = bytearray()
            for offset in range(0, length, 49157):
                count = min(49157, length - offset)
                out = (c_uint8 * count)()
                assert functions["read_at"](archive, offset, out, count) == 0
                assembled += out
            assert assembled == expected
            assert functions["read_at"](archive, length, None, 0) == 0
            invalid_out = (c_uint8 * 1)(0xa7)
            assert functions["read_at"](archive, length, invalid_out, 1) == 65
            assert functions["read_at"](archive, length + 1, None, 0) == 65
            assert invalid_out[0] == 0xa7
        finally:
            assert functions["close"](archive) == 0

    checks = {}
    for path in assets:
        encoded = path.read_bytes()
        assert sha256(encoded).hexdigest() == ASSET_SHA[path.name]
        expanded = gzip.decompress(encoded)
        length = len(expanded)
        check(encoded, length, expanded)
        corrupt_crc = encoded[:-8] + bytes([encoded[-8] ^ 1]) + encoded[-7:]
        negatives = [encoded[:-1], corrupt_crc, encoded + b"x", encoded + gzip.compress(b"other"), b"plain"]
        for bad in negatives:
            check(bad, length, None)
        check(encoded, length - 1, None)
        checks[path.name] = {"expanded_bytes": length, "expanded_sha256": sha256(expanded).hexdigest(),
                             "rejection_cases": len(negatives) + 1, "read_bounds_also_checked": True}
    assert set(checks) == set(ASSET_SHA)
    return {"closed_stdin_preserved": closed_stdin, "assets": checks}


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("library", type=lambda value: Path(value).resolve())
    p.add_argument("assets", type=Path, nargs=2)
    p.add_argument("--closed-stdin", action="store_true")
    args = p.parse_args()
    print(json.dumps(verify(args.library, args.assets, closed_stdin=args.closed_stdin), indent=2))
