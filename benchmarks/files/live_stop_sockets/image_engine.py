"""Call the established native catalog ABI from the same local broker."""

import csv
import ctypes as c
from hashlib import sha256
import io
from time import perf_counter
from typing import NamedTuple

IMAGE_BYTES = 383921
IMAGE_SHA256 = "6e21282f32c9889ea884365d2a097123a41c65a83f690234ce95557947651455"
MISSING = 0xFFFFFFFFFFFFFFFF
INVALID = MISSING - 1


class Result(NamedTuple):
    category: str
    name: str = ""

    def encode(self):
        destination = io.StringIO(newline="")
        csv.writer(destination, lineterminator="\n").writerow(self)
        return destination.getvalue().encode()


class ImageEngine:
    def __init__(self, library, index_file):
        self.library = library
        self.index = index_file
        self.starts = []
        self.first_queries_ms = []
        self.validate_ms = None

    async def __aenter__(self):
        began = perf_counter()
        with self.index.open("rb") as index:
            self.bytes = index.read(IMAGE_BYTES + 1)
        assert len(self.bytes) == IMAGE_BYTES
        assert sha256(self.bytes).hexdigest() == IMAGE_SHA256
        self.raw = c.create_string_buffer(self.bytes)
        implementation = c.CDLL(str(self.library))
        implementation.catalog_validate.argtypes = (c.c_void_p, c.c_size_t)
        implementation.catalog_validate.restype = c.c_int32
        assert implementation.catalog_validate(self.raw, len(self.bytes)) == 1
        self.lookup = implementation.catalog_lookup
        self.lookup.argtypes = (c.c_void_p, c.c_size_t, c.c_char_p, c.c_size_t)
        self.lookup.restype = c.c_size_t
        self.starts.append(1)
        self.validate_ms = (perf_counter()-began)*1000
        return self

    async def __aexit__(self, *_):
        pass

    async def query(self, request):
        begin = perf_counter()
        body = request.removesuffix(b"\n").removesuffix(b"\r")
        if b"\r" in body:
            return Result("invalid").encode()
        try:
            key, = list(csv.reader(io.StringIO(body.decode("utf-8")), strict=True))[0]
        except (IndexError, ValueError, csv.Error):
            return Result("invalid").encode()
        code = key.encode()
        result = self.lookup(self.raw,len(self.bytes),code,len(code))
        if not self.first_queries_ms:
            self.first_queries_ms.append((perf_counter()-begin)*1000)
        if result == INVALID:
            return Result("invalid").encode()
        if result == MISSING:
            return Result("missing").encode()
        begin, width = result >> 32, result & 0xFFFFFFFF
        assert begin+width <= len(self.bytes)
        name = self.bytes[begin:begin+width].decode()
        return Result("found",name).encode() if name else Result("unnamed").encode()
