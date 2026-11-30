from hashlib import sha256
from pathlib import Path
import gzip
import json
import struct
import subprocess
from tempfile import TemporaryDirectory

url = "https://r2-public.protomaps.com/protomaps-sample-datasets/terrarium_z9.pmtiles"
etag = '"be1fc804b09a44928671424779b251e8-114"'
extent = 30_543_645_671
png_sha256 = "7209e9e1ac306e14ea9d172e5cd13306b794d779d4c1c5dfbe3d505c7cf40d46"
ranges = []

def fetch(offset, length):
    with TemporaryDirectory() as temp:
        header = Path(temp) / "headers"
        end = offset + length - 1
        data = subprocess.check_output([
            "curl", "--fail", "--silent", "--show-error", "--max-time", "15",
            "--max-filesize", str(length), "--range", f"{offset}-{end}",
            "--header", f"If-Match: {etag}", "--dump-header", header, url,
        ])
        lines = header.read_text().splitlines()
        assert any(line.startswith("HTTP/") and " 206 " in line for line in lines), lines
        fields = {}
        for line in lines:
            if ":" in line:
                key, value = line.split(":", 1)
                fields[key.lower()] = value.strip()
        assert fields["content-range"] == f"bytes {offset}-{end}/{extent}"
        assert fields["etag"] == etag and len(data) == length
        ranges.append((offset, data))
        return data

def entries(compressed):
    stream = iter(gzip.decompress(compressed))
    def varint():
        n = 0
        for shift in range(0, 64, 7):
            byte = next(stream)
            n |= (byte & 127) << shift
            if byte < 128:
                return n
        raise ValueError("invalid directory integer")
    count = varint()
    ids, runs, lengths, offsets = [[varint() for _ in range(count)] for _ in range(4)]
    position = 0
    for index, value in enumerate(offsets):
        position = value - 1 if value else position + lengths[index - 1]
        offsets[index] = position
    return sum(ids), runs[-1], lengths[-1], offsets[-1]

root = fetch(0, 16_384)
assert root[:8] == b"PMTiles\x03"
root_start, root_size, _, _, leaf_base, _, tile_base, _ = struct.unpack_from("<8Q", root, 8)
_, run, leaf_size, leaf_relative = entries(root[root_start:root_start + root_size])
assert run == 0 and leaf_size == 3328
leaf = fetch(leaf_base + leaf_relative, leaf_size)
tile_id, run, tile_size, tile_relative = entries(leaf)
assert run > 0 and tile_base + tile_relative == 30_543_560_756 and tile_size == 84_915
png = fetch(tile_base + tile_relative, tile_size)
assert sha256(png).hexdigest() == png_sha256

output = Path("terrarium-partial.pmtiles")
with output.open("xb") as file:
    file.truncate(extent)
    for offset, bytes_ in ranges:
        file.seek(offset)
        file.write(bytes_)
print(json.dumps({
    "url": url,
    "etag": etag,
    "logical_archive_bytes": extent,
    "allocated_bytes": output.stat().st_blocks * 512,
    "windows": [{"offset": offset, "length": len(data), "sha256": sha256(data).hexdigest()}
                for offset, data in ranges],
    "selected_tile": {"coordinates": [9, 511, 0], "hilbert_id": tile_id, "sha256": png_sha256},
}, indent=2))
