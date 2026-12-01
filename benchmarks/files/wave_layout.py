"""Independent streaming control for the strict RIFF/WAVE PCM layout profile."""

from struct import pack, unpack


LIMIT = 1 << 30
WINDOW = 32768
PCM_GUID = bytes.fromhex("0100000000001000800000aa00389b71")


def rejected(reason):
    return 65, {"error": reason}


def reference(source):
    header = source.read(12)
    if len(header) != 12:
        return rejected("truncated_riff_header")
    if header[:4] != b"RIFF" or header[8:] != b"WAVE":
        return rejected("unsupported_container")
    total, = unpack("<I", header[4:8])
    if total < 4 or total + 8 > LIMIT:
        return rejected("invalid_riff_size")
    left = total - 4
    chunks = 0
    description = None
    frames = None
    while left:
        if left < 8:
            return rejected("invalid_riff_tail")
        header = source.read(8)
        if len(header) != 8:
            return rejected("truncated_chunk_header")
        kind, length = unpack("<4sI", header)
        padded = length + (length & 1)
        if padded + 8 > left:
            return rejected("chunk_outside_riff")
        remaining = length
        if kind == b"fmt ":
            if description or frames is not None:
                return rejected("fmt_order")
            if length < 16:
                return rejected("short_fmt")
            pcm = source.read(16)
            if len(pcm) != 16:
                return rejected("truncated_fmt")
            encoding, channels, rate, byte_rate, align, bits = unpack("<HHIIHH", pcm)
            if encoding not in (1, 0xfffe) or bits not in (8, 16, 24, 32):
                return rejected("unsupported_pcm")
            if not channels or not rate or align != channels * (bits // 8) or byte_rate != rate * align:
                return rejected("invalid_pcm_layout")
            description = dict(channels=channels, sample_rate=rate, bits_per_sample=bits, block_align=align)
            remaining -= 16
            if encoding == 0xfffe:
                if length < 40:
                    return rejected("unsupported_pcm")
                extension = source.read(24)
                if len(extension) < 24:
                    return rejected("truncated_fmt")
                extra_bytes, valid_bits, _, subtype = unpack("<HHI16s", extension)
                if not 22 <= extra_bytes <= length - 18 or valid_bits != bits or subtype != PCM_GUID:
                    return rejected("unsupported_pcm")
                remaining -= 24
        elif kind == b"data":
            if not description or frames is not None:
                return rejected("data_order")
            align = description["block_align"]
            if length % align:
                return rejected("partial_pcm_frame")
            frames = length // align
        while remaining:
            portion = source.read(min(remaining, WINDOW))
            if not portion:
                return rejected("truncated_payload")
            remaining -= len(portion)
        if length & 1:
            pad = source.read(1)
            if not pad:
                return rejected("missing_padding")
            if pad != b"\x00":
                return rejected("nonzero_padding")
        left -= 8 + padded
        chunks += 1
    if source.read(1):
        return rejected("trailing_bytes")
    if not description:
        return rejected("missing_fmt")
    if frames is None:
        return rejected("missing_data")
    return 0, dict(**description, frames=frames, chunks=chunks)


def chunk(kind, payload, pad=b"\x00"):
    return pack("<4sI", kind, len(payload)) + payload + (pad if len(payload) % 2 else b"")


def riff(contents):
    return pack("<4sI4s", b"RIFF", 4 + len(contents), b"WAVE") + contents


def format_data(encoding=1, channels=2, rate=48000, byte_rate=192000, align=4, bits=16):
    return pack("<HHIIHH", encoding, channels, rate, byte_rate, align, bits)


def controls():
    fmt = chunk(b"fmt ", format_data())
    sound = chunk(b"data", b"\x01\x00\x02\x00")
    odd = chunk(b"JUNK", b"odd")
    good = riff(fmt + odd + sound)
    extra_fmt = chunk(b"fmt ", format_data() + b"\x00\x00")
    return {
        "valid": good,
        "fmt_extension": riff(extra_fmt + sound),
        "empty_pcm": riff(fmt + chunk(b"data", b"")),
        "empty_file": b"",
        "short_riff_header": good[:10],
        "rf64": b"RF64" + good[4:],
        "invalid_riff_size": b"RIFF" + pack("<I", 3) + b"WAVE",
        "invalid_riff_tail": riff(b"aa"),
        "cut_chunk_header": good[:16],
        "child_size_outside": riff(b"JUNK" + pack("<I", 0xffffffff)),
        "missing_fmt": riff(odd),
        "missing_data": riff(fmt),
        "short_fmt": riff(chunk(b"fmt ", bytes(15)) + sound),
        "cut_fmt": good[:33],
        "extended_pcm": riff(chunk(b"fmt ", format_data(encoding=0xfffe) + bytes(24)) + sound),
        "invalid_rate": riff(chunk(b"fmt ", format_data(rate=0)) + sound),
        "invalid_align": riff(chunk(b"fmt ", format_data(align=2)) + sound),
        "partial_pcm_frame": riff(fmt + chunk(b"data", bytes(5))),
        "missing_padding": riff(fmt + sound + odd)[:-1],
        "nonzero_padding": riff(fmt + sound + chunk(b"JUNK", b"odd", pad=b"\x01")),
        "cut_data": good[:-1],
        "data_first": riff(sound + fmt),
        "data_twice": riff(fmt + sound + sound),
        "fmt_twice": riff(fmt + fmt + sound),
        "after_riff": good + b"x",
    }
