"""Project regular files from an approved source archive into a tree checklist."""

from argparse import ArgumentParser
from gzip import GzipFile
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import tarfile

MANIFEST_CAPACITY = 1 << 20
ARCHIVE_CAPACITY = 32 << 20
EXPANDED_CAPACITY = 128 << 20
MEMBER_CAPACITY = 35000
FILE_CAPACITY = 128 << 10
LARGE_FILE_CAPACITY = 16 << 20
ENTRY_CAPACITY = 4096
READ_BUDGET = 32 << 20


class BoundedArchive:
    def __init__(self, stream):
        self.stream = stream
        self.remaining = EXPANDED_CAPACITY

    def read(self, size):
        data = self.stream.read(min(size, self.remaining + 1))
        self.remaining -= len(data)
        if self.remaining < 0:
            raise ValueError("decompressed archive exceeds its byte limit")
        return data


def canonical_name(name):
    data = name.encode("ascii")
    parts = data.split(b"/")
    if (len(data) >= 1024 or any(part in (b"", b".", b"..") for part in parts)
            or any(char < 32 or char > 126 or char == ord("\\") for char in data)):
        raise ValueError(f"unsupported relative name: {name!r}")
    return data


def project(source, expected, prefix, *, allow_large=False):
    if len(expected) != 64 or any(char not in "0123456789abcdef" for char in expected):
        raise ValueError("expected a canonical SHA-256 for the source archive")
    prefix = canonical_name(prefix).decode("ascii") + "/"
    with source.open("rb") as stream:
        payload = stream.read(ARCHIVE_CAPACITY + 1)
    if len(payload) > ARCHIVE_CAPACITY or sha256(payload).hexdigest() != expected:
        raise ValueError("source archive exceeds its bound or its SHA-256 differs")

    rows = {}
    total = 0
    file_capacity = LARGE_FILE_CAPACITY if allow_large else FILE_CAPACITY
    with GzipFile(fileobj=BytesIO(payload)) as expanded, \
            tarfile.open(fileobj=BoundedArchive(expanded), mode="r|") as archive:
        for index, member in enumerate(archive, start=1):
            if index > MEMBER_CAPACITY:
                raise ValueError("archive exceeds its member limit")
            if not member.name.startswith(prefix) or member.name == prefix:
                continue
            name = canonical_name(member.name[len(prefix):])
            if member.isdir():
                continue
            if (not member.isreg() or not 0 <= member.size <= file_capacity
                    or name in rows or len(rows) == ENTRY_CAPACITY):
                raise ValueError(f"unsupported archive entry: {member.name!r}")
            stream = archive.extractfile(member)
            if stream is None:
                raise ValueError(f"missing archive contents: {member.name!r}")
            with stream:
                data = stream.read()
            if len(data) != member.size:
                raise ValueError(f"incomplete archive entry: {member.name!r}")
            total += member.size
            if total + len(rows) + 1 > READ_BUDGET:
                raise ValueError("checklist exceeds its total read budget")
            rows[name] = (len(data), sha256(data).hexdigest())

    manifest = bytearray(f"tree-v1\t{expected}\n", "ascii")
    for name, (size, digest) in sorted(rows.items()):
        manifest.extend(f"{digest}\t{size}\t".encode("ascii") + name + b"\n")
    if not rows or len(manifest) > MANIFEST_CAPACITY:
        raise ValueError("checklist is empty or exceeds its byte limit")
    return bytes(manifest), len(rows), total


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("approval")
    parser.add_argument("archive_prefix")
    parser.add_argument("output", type=Path)
    parser.add_argument("--profile", choices=("compact", "large"), default="compact")
    args = parser.parse_args()
    try:
        manifest, entries, size = project(
            args.archive, args.approval, args.archive_prefix, allow_large=args.profile == "large",
        )
        with args.output.open("xb") as destination:
            destination.write(manifest)
    except (OSError, UnicodeError, ValueError, tarfile.TarError) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps({"entries": entries, "bytes": size, "manifest_sha256": sha256(manifest).hexdigest()}))


if __name__ == "__main__":
    main()
