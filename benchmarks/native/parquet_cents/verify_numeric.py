"""Verify the native numeric component without a Parquet decoder."""

from argparse import ArgumentParser
from ctypes import CDLL, POINTER, c_int32, c_size_t, c_uint8, c_uint32
from hashlib import file_digest
import json
import math
from pathlib import Path
from random import Random
import struct

from benchmarks.native.parquet_cents.construction import STATE_BYTES, state_for
from benchmarks.native.parquet_cents.numeric import LIMIT, cents_from_float


def verify_converter(library):
    decode = CDLL(str(library)).decode_cents
    decode.argtypes = [c_uint32,c_uint32,POINTER(c_uint8),c_size_t]
    decode.restype = c_int32
    generator = Random(0x56b1)
    mask = (1<<52)-1
    words = [generator.getrandbits(64) for _ in range(65536)]
    for exponent in range(2048):
        for sign in (0,1):
            for fraction in (0,mask,generator.getrandbits(52)):
                words.append((sign<<63) | (exponent<<52) | fraction)
    for base in (-LIMIT/100, LIMIT/100, -0.375, -0.125, 0.125, 0.375, 0.015, 2.675):
        for value in (math.nextafter(base,-math.inf),base,math.nextafter(base,math.inf)):
            (bits,) = struct.unpack(">Q",struct.pack(">d",value))
            words.append(bits)
    sentinel = bytes([197]*8)
    typed = c_uint8*8
    counts = {"accepted":0,"rejected":0}
    for bits in words:
        value = struct.unpack(">d",bits.to_bytes(8,"big"))[0]
        target = typed.from_buffer_copy(sentinel)
        status = decode(bits >> 32, bits & 0xffffffff, target, 8)
        try:
            exact = cents_from_float(value).to_bytes(8,"little",signed=True)
        except (OverflowError,ValueError):
            assert status == 65 and bytes(target) == sentinel,(bits,status,bytes(target))
            counts["rejected"] += 1
        else:
            assert status == 0 and bytes(target) == exact,(bits,status,bytes(target),exact)
            counts["accepted"] += 1
    return counts


def verify_offsets(library):
    batch = CDLL(str(library)).parquet_total_cents_batch
    pointer = POINTER(c_uint8)
    column = (pointer,c_size_t,pointer,c_size_t,c_size_t)
    batch.argtypes = [*column,*column,c_size_t,pointer,c_size_t,pointer,c_size_t]
    batch.restype = c_int32

    def memory(data):
        return (c_uint8*len(data)).from_buffer_copy(data)

    zones = memory(struct.pack("<4i",1,2147483647,265,2))
    zone_mask = memory(b"\xbf\xfd")
    amounts = memory(struct.pack("<4d",0.125,-0.375,float("nan"),0.015))
    amount_mask = memory(b"\xff\xfd")
    previous = memory(bytes(STATE_BYTES))
    output = memory(bytes([91])*STATE_BYTES)
    status = batch(zones,len(zones),zone_mask,len(zone_mask),5,
                   amounts,len(amounts),amount_mask,len(amount_mask),7,4,
                   previous,len(previous),output,len(output))
    assert status == 0 and bytes(previous) == bytes(STATE_BYTES)
    assert bytes(output) == state_for({0:(1,1,-38),1:(1,1,12),2:(1,1,1),265:(1,0,0)})
    return True


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("library", type=Path)
    args = parser.parse_args()
    library = args.library.resolve()
    with library.open("rb") as source:
        digest = file_digest(source, "sha256").hexdigest()
    print(json.dumps(dict(library_sha256=digest, rounding_patterns=verify_converter(library),
                          distinct_nonzero_validity_offsets=verify_offsets(library)), indent=2))
