"""Replay a real TurboJPEG compression-mode transition across three releases."""

from argparse import ArgumentParser
from collections import Counter
from contextlib import ExitStack, contextmanager
import ctypes as c
from hashlib import sha256
import json
from pathlib import Path
from platform import machine, system
from tempfile import TemporaryDirectory

from benchmarks.compatibility.zlib.zlib_count_contract import command
from benchmarks.native.native_format import library_name


RELEASES = {
    "2.1.5.1": "8ecba3647edb6dd940463fedf38ca33a8e2a73d1",
    "3.0.0": "6c87537f60941f3c265c339fe60d1e31d2a42ccf",
    "3.1.0": "20ade4dea9589515a69793e447a6c6220b464535",
}
SIZES = ((7, 5), (11, 9), (16, 8))
EPISODES = ((0, 0, 0), (1, 1, 1), (0, 1, 0, 0), (1, 0, 1, 0))
POLICIES = ("reuse", "recreate_on_disable", "recreate_on_change")
CMAKE_CONFIGURE = ["cmake", "-DCMAKE_BUILD_TYPE=Release", "-DCMAKE_C_COMPILER=clang",
                   "-DWITH_SIMD=ON", "-DENABLE_STATIC=OFF"]
BYTE_POINTER = c.POINTER(c.c_ubyte)


def build(repository, version, commit, root, *, static=False):
    actual = command(["git", "rev-parse", f"{version}^{{commit}}"], repository).decode().strip()
    if actual != commit:
        raise ValueError(f"{version} must resolve to {commit}")
    root.mkdir()
    archive = command(["git", "archive", commit], repository)
    command(["tar", "-xf", "-", "-C", root], root, stdin=archive)
    include = root / "src" if (root / "src" / "turbojpeg.h").is_file() else root
    output = root / "build"
    options = ["-DENABLE_STATIC=ON", "-DENABLE_SHARED=OFF"] if static else []
    command([*CMAKE_CONFIGURE, *options, "-S", root, "-B", output], root)
    target = "turbojpeg-static" if static else "turbojpeg"
    command(["cmake", "--build", output, "--target", target, "-j", "4"], root)
    filename = "libturbojpeg.a" if static else library_name("libturbojpeg")
    return output / filename, include


def constants(include, build_dir, modern):
    names = ["TJPF_RGB", "TJSAMP_444"]
    if modern:
        names += ["TJINIT_COMPRESS", "TJPARAM_LOSSLESS", "TJPARAM_QUALITY", "TJPARAM_SUBSAMP"]
    return c_constants(include, build_dir, names)


def c_constants(include, build_dir, names):
    source = '#include <stdio.h>\n#include "turbojpeg.h"\nint main(void) {\n'
    source += "".join(f'printf("%d\\n", {name});\n' for name in names) + "}\n"
    executable = build_dir / "header-constants"
    command(["clang", "-std=c17", "-I", include, "-x", "c", "-", "-o", executable], build_dir,
            stdin=source.encode())
    values = command([executable], build_dir).splitlines()
    return dict(zip(names, map(int, values), strict=True))


class TurboJpeg:
    def __init__(self, image, include, *, modern):
        self.library = c.CDLL(str(image))
        self.values = constants(include, image.parent, modern)
        self.modern = modern
        self.open_decoder = self.bind("tjInitDecompress", c.c_void_p)
        self.close_legacy = self.bind("tjDestroy", c.c_int, c.c_void_p)
        self.error = self.bind("tjGetErrorStr2", c.c_char_p, c.c_void_p)
        self.read_header = self.bind("tjDecompressHeader3", c.c_int, c.c_void_p, BYTE_POINTER, c.c_ulong,
                                     *([c.POINTER(c.c_int)] * 4))
        self.decompress = self.bind("tjDecompress2", c.c_int, c.c_void_p, BYTE_POINTER, c.c_ulong, BYTE_POINTER,
                                    *([c.c_int] * 5))
        if modern:
            self.open = self.bind("tj3Init", c.c_void_p, c.c_int)
            self.close = self.bind("tj3Destroy", None, c.c_void_p)
            self.select = self.bind("tj3Set", c.c_int, c.c_void_p, c.c_int, c.c_int)
            self.query = self.bind("tj3Get", c.c_int, c.c_void_p, c.c_int)
            self.encode = self.bind("tj3Compress8", c.c_int, c.c_void_p, BYTE_POINTER, *([c.c_int] * 4),
                                    c.POINTER(BYTE_POINTER), c.POINTER(c.c_size_t))
            self.free = self.bind("tj3Free", None, c.c_void_p)
        else:
            self.open = self.bind("tjInitCompress", c.c_void_p)
            self.close = self.close_legacy
            self.encode = self.bind("tjCompress2", c.c_int, c.c_void_p, BYTE_POINTER, *([c.c_int] * 4),
                                    c.POINTER(BYTE_POINTER), c.POINTER(c.c_ulong), *([c.c_int] * 3))
            self.free = self.bind("tjFree", None, BYTE_POINTER)

    def bind(self, symbol, returns, *arguments):
        function = getattr(self.library, symbol)
        function.restype = returns
        function.argtypes = arguments
        return function

    @contextmanager
    def compressor(self):
        handle = self.open(self.values["TJINIT_COMPRESS"]) if self.modern else self.open()
        if not handle:
            raise ValueError("TurboJPEG failed to allocate a compressor")
        try:
            if self.modern:
                for parameter, value in (("TJPARAM_QUALITY", 90), ("TJPARAM_SUBSAMP", self.values["TJSAMP_444"])):
                    if self.select(handle, self.values[parameter], value) != 0:
                        raise ValueError(f"TurboJPEG rejected {parameter}")
            yield handle
        finally:
            if self.close(handle) not in (None, 0):
                raise ValueError("TurboJPEG failed to destroy the compressor")

    def compress(self, handle, width, height, pixels, requested):
        source = (c.c_ubyte * len(pixels)).from_buffer_copy(pixels)
        output = BYTE_POINTER()
        size = c.c_size_t() if self.modern else c.c_ulong()
        arguments = (handle, source, width, width * 3, height, self.values["TJPF_RGB"],
                     c.byref(output), c.byref(size))
        configured = None
        accepted = None
        try:
            if self.modern:
                mode = self.values["TJPARAM_LOSSLESS"]
                accepted = self.select(handle, mode, requested)
                configured = self.query(handle, mode)
                status = self.encode(*arguments)
            else:
                if requested:
                    raise ValueError("the legacy contract only requests lossy JPEG")
                status = self.encode(*arguments, self.values["TJSAMP_444"], 90, 0)
            if status != 0 or not output or not 0 < size.value < 64 * 1024:
                raise ValueError("TurboJPEG failed to produce a bounded image")
            return c.string_at(output, size.value), accepted, configured
        finally:
            if output:
                self.free(output)

    def read_pixels(self, encoded, expected_size):
        handle = self.open_decoder()
        if not handle:
            raise ValueError("TurboJPEG failed to allocate the independent decoder")
        try:
            incoming = (c.c_ubyte * len(encoded)).from_buffer_copy(encoded)
            width, height, sampling, color = (c.c_int() for _ in range(4))
            if self.read_header(handle, incoming, len(encoded), c.byref(width), c.byref(height),
                                c.byref(sampling), c.byref(color)) != 0:
                raise ValueError("the reference decoder rejected the generated header")
            if (width.value, height.value) != expected_size:
                raise ValueError("the output frame changed its dimensions")
            pixels = (c.c_ubyte * (width.value * height.value * 3))()
            if self.decompress(handle, incoming, len(encoded), pixels, width.value, width.value * 3,
                               height.value, self.values["TJPF_RGB"], 0) != 0:
                raise ValueError("the reference decoder rejected the generated image", self.error(handle).decode(),
                                 frame_mode(encoded), expected_size)
            return bytes(pixels)
        finally:
            self.close_legacy(handle)


def frame_mode(encoded):
    """Inspect the frame marker directly rather than calling an encoder query."""
    if encoded[:2] != b"\xff\xd8":
        raise ValueError("missing JPEG start of image")
    position = 2
    while position + 4 <= len(encoded):
        if encoded[position] != 0xFF:
            break
        marker = encoded[position + 1]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3):
            return "lossless" if marker == 0xC3 else "lossy"
        length = int.from_bytes(encoded[position + 2:position + 4], "big")
        if marker in (0xD9, 0xDA) or length < 2:
            break
        position += length + 2
    raise ValueError("missing supported JPEG frame marker before the data scan")


def replay(codec, oracle, policy):
    outcomes = Counter()
    allocations = 0
    mode_matches = 0
    diagnostics = []
    bitstreams = sha256()
    for width, height in SIZES:
        pixels = bytes((index * 71 + index * index * 17) % 256 for index in range(width * height * 3))
        for modes in EPISODES if codec.modern else EPISODES[:1]:
            with ExitStack() as owner:
                previous = None
                for position, requested in enumerate(modes):
                    reset = (policy == "recreate_on_change" and previous != requested
                             or policy == "recreate_on_disable" and previous == 1 and requested == 0)
                    if previous is None or reset:
                        owner.close()
                        handle = owner.enter_context(codec.compressor())
                        allocations += 1
                    encoded, accepted, configured = codec.compress(handle, width, height, pixels, requested)
                    bitstreams.update(len(encoded).to_bytes(8, "big"))
                    bitstreams.update(encoded)
                    actual = frame_mode(encoded)
                    if codec.modern and (accepted, configured) != (0, requested):
                        raise ValueError("the encoder's mode change must report success and the requested value")
                    reference = oracle.read_pixels(encoded, (width, height))
                    matches_pixels = reference == pixels
                    want = "lossless" if requested else "lossy"
                    if actual == "lossless" and not matches_pixels:
                        raise ValueError("a lossless frame must preserve the source pixels exactly")
                    outcomes[actual] += 1
                    mode_matches += actual == want
                    if actual != want:
                        diagnostics.append(dict(width=width, height=height, episode=list(modes),
                                                position=position, previous=previous,
                                                configured=configured, set_status=accepted, requested=want,
                                                frame=actual, exact_pixels=matches_pixels))
                    previous = requested
    return dict(frames=dict(outcomes), mode_matches=mode_matches, encoder_acquisitions=allocations,
                mismatches=diagnostics, bitstreams_sha256=bitstreams.hexdigest())


def run(repository, root):
    images = {version: build(repository, version, commit, root / version)
              for version, commit in RELEASES.items()}
    oracle = TurboJpeg(*images["3.1.0"], modern=True)
    reports = {}
    for version, (image, headers) in images.items():
        codec = TurboJpeg(image, headers, modern=False)
        legacy = replay(codec, oracle, "reuse")
        if legacy["mismatches"] or legacy["mode_matches"] != 9:
            raise ValueError("the retained legacy client must still produce its designated mode", version)
        observed = {}
        selected = None
        if version != "2.1.5.1":
            codec = TurboJpeg(image, headers, modern=True)
            observed = {policy: replay(codec, oracle, policy) for policy in POLICIES}
            failures = len(observed["reuse"]["mismatches"])
            if failures != (12 if version == "3.0.0" else 0):
                raise ValueError("the historical reused-handle transition disagrees with the release change", version)
            if any(observed[policy]["mismatches"] for policy in POLICIES[1:]):
                raise ValueError("the portable lifecycle strategies produced the wrong mode", version)
            selected = min((policy for policy in POLICIES if not observed[policy]["mismatches"]),
                           key=lambda policy: observed[policy]["encoder_acquisitions"])
        reports[version] = dict(commit=RELEASES[version], library_sha256=sha256(image.read_bytes()).hexdigest(),
                                legacy=legacy, modern=observed, fewest_acquisitions=selected)
    return dict(target=f"{system()} {machine()}", compiler=command(["clang", "--version"], root).decode().splitlines()[0],
                reports=reports)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path, help="libjpeg-turbo Git repository with the three pinned tags")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-turbojpeg-") as temporary:
        result = run(args.repository.resolve(), Path(temporary).resolve())
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
