"""Calibrate output and input counts against released zlib libraries."""

from argparse import ArgumentParser
from collections import Counter
import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import zlib


RELEASES = {
    "v1.2.8": ("50893291621658f355bc5b4d450a8d06a563053d", ("uncompress",)),
    "v1.2.9": ("2fa463bacfff79181df1a5270fb67cc679a53e71", ("uncompress", "uncompress2")),
    "v1.3.2": ("da607da739fa6047df13e66a2af6b8bec7c2a498", ("uncompress", "uncompress2", "uncompress_z", "uncompress2_z")),
}
Z_OK = 0
Z_BUF_ERROR = -5
FILL = b"\xa5"
GUARD = FILL * 8


def command(args, cwd, *, env=None, stdin=None):
    result = subprocess.run(args, cwd=cwd, env=env, input=stdin, capture_output=True, timeout=90)
    if result.returncode:
        raise ValueError(f"{args[0]} failed: " + (result.stderr or result.stdout)[-2500:].decode(errors="replace"))
    return result.stdout


def build(repository, version, commit, directory, compiler):
    revision = command(["git", "rev-parse", f"{version}^{{commit}}"], repository).decode().strip()
    if revision != commit:
        raise ValueError(f"{version} must resolve to {commit}")
    directory.mkdir()
    source = command(["git", "archive", commit], repository)
    command(["tar", "-x", "-f", "-"], directory, stdin=source)
    # Prevent the historical classic-Mac fdopen stub on the current Darwin SDK.
    options = "-std=gnu17 -O2 -Dfdopen=fdopen -Wno-deprecated-non-prototype"
    env = {**os.environ, "CC": compiler, "CFLAGS": options}
    command(["./configure", "--static"], directory, env=env)
    command(["make", "-j2", "libz.a"], directory, env=env)
    archive = directory / "libz.a"
    image = directory / "libz-calibration.dylib"
    command([compiler, "-dynamiclib", "-Xlinker", "-force_load", "-Xlinker", archive,
             "-install_name", "@rpath/libz-calibration.dylib", "-o", image], directory)
    library = ctypes.CDLL(str(image))
    library.zlibVersion.restype = ctypes.c_char_p
    if library.zlibVersion() != version[1:].encode():
        raise ValueError("unexpected library version returned by the loaded image")
    return library


def fixtures():
    for plain in (b"", b"a", b"xy" * 12, bytes(range(256)), b"header" * 256):
        for level in (0, 6, 9):
            payload = zlib.compress(plain, level)
            for tail in (b"", b"remainder", zlib.compress(b"second", level)):
                capacities = {len(plain), len(plain) + 7}
                if len(plain) > 1:
                    capacities.add(len(plain) - 1)
                for capacity in sorted(capacities):
                    yield plain, payload, tail, capacity


def bind(library, symbol):
    length = ctypes.c_size_t if symbol.endswith("_z") else ctypes.c_ulong
    pointer = ctypes.POINTER(length)
    reports_input = symbol in ("uncompress2", "uncompress2_z")
    native = getattr(library, symbol)
    native.argtypes = (ctypes.c_void_p, pointer, ctypes.c_void_p, pointer if reports_input else length)
    native.restype = ctypes.c_int

    def observe(case):
        plain, payload, tail, capacity = case
        buffer = GUARD + FILL * capacity + GUARD
        target = (ctypes.c_ubyte * len(buffer)).from_buffer_copy(buffer)
        source = payload + tail
        incoming = (ctypes.c_ubyte * len(source)).from_buffer_copy(source)
        written, consumed = length(capacity), length(len(source))
        status = native(ctypes.byref(target, len(GUARD)), ctypes.byref(written), incoming,
                        ctypes.byref(consumed) if reports_input else consumed)
        produced = bytes(target)
        if produced[:len(GUARD)] != GUARD or produced[-len(GUARD):] != GUARD or bytes(incoming) != source:
            raise ValueError("a bounded decode changed the input or a guard byte")
        actual = produced[len(GUARD):-len(GUARD)]
        expected = plain[:capacity] + FILL * max(0, capacity - len(plain))
        wanted = Z_OK if capacity >= len(plain) else Z_BUF_ERROR
        if (status, written.value, actual) != (wanted, min(len(plain), capacity), expected):
            raise ValueError(f"{symbol} disagreed with the plaintext and its destination capacity")
        if reports_input and status == Z_OK and consumed.value != len(payload):
            raise ValueError(f"{symbol} did not report exactly the first stream's input length")
        return status, written.value, consumed.value if reports_input else None, sha256(actual).hexdigest()
    return observe


def study(repository, root, compiler):
    observations = {}
    releases = {}
    cases = list(fixtures())
    for version, (commit, symbols) in RELEASES.items():
        library = build(repository, version, commit, root / version, compiler)
        exports = {}
        for symbol in symbols:
            function = bind(library, symbol)
            rows = [function(case) for case in cases]
            observations[version, symbol] = rows
            statuses = Counter(row[0] for row in rows)
            exports[symbol] = {
                "passed": statuses[Z_OK],
                "output_too_small": statuses[Z_BUF_ERROR],
                "consumption_distinguishes_tail": sum(
                    row[2] is not None and row[0] == Z_OK and bool(case[2]) for row, case in zip(rows, cases)
                ),
                "observations_sha256": sha256(json.dumps(rows).encode()).hexdigest(),
            }
        releases[version] = {"commit": commit, "symbols": exports}
    legacy = [rows for (_, symbol), rows in observations.items() if symbol in ("uncompress", "uncompress_z")]
    details = [rows for (_, symbol), rows in observations.items() if symbol in ("uncompress2", "uncompress2_z")]
    if any(rows != legacy[0] for rows in legacy) or any(rows != details[0] for rows in details):
        raise ValueError("real releases differed on the calibrated input set")
    return {
        "compiler": command([compiler, "--version"], root).decode().splitlines()[0],
        "fixture_compressor_version": zlib.ZLIB_RUNTIME_VERSION,
        "frozen_cases": len(cases),
        "releases": releases,
        "legacy_observations_match": True,
        "detailed_observations_match": True,
    }


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path, help="local zlib repository containing the pinned release tags")
    parser.add_argument("--cc", default="clang")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="coctra-zlib-") as root:
        results = study(args.repository.resolve(), Path(root), args.cc)
    print(json.dumps(results, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
