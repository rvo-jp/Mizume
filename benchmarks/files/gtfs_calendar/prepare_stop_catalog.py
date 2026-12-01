"""Verify one approved stops.txt member and atomically replace the stop catalog."""

from argparse import ArgumentParser
from hashlib import sha256
import json
import os
from pathlib import Path
from stat import S_ISREG
from struct import Struct
from subprocess import DEVNULL, PIPE, SubprocessError, run
import sys
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
import zlib

from .mbta_import import bounded_chunks, digest, open_nonblocking, verified_snapshot


MEMBER = "stops.txt"
LOCAL_HEADER = Struct("<4s5H3I2H")
CHUNK = 1024 * 1024


def selected_member(feed):
    matches = [info for info in feed.infolist() if info.filename == MEMBER]
    if len(matches) != 1 or matches[0].orig_filename != MEMBER:
        raise ValueError(f"the archive must contain exactly one {MEMBER}")
    info, = matches
    if info.compress_type not in (ZIP_STORED, ZIP_DEFLATED) or info.flag_bits & ~0x800 or info.volume:
        raise BadZipFile("unsupported archive member compression, flags, or disk")
    if info.compress_type == ZIP_STORED and info.compress_size != info.file_size:
        raise BadZipFile("stored archive member sizes disagree")
    return info


def seek_payload(snapshot, feed, info):
    # Reuse ZipFile's local-name and overlapping-entry checks before reading the same snapshot.
    with feed.open(info):
        pass
    snapshot.seek(info.header_offset)
    magic, _, flags, method, _, _, crc, packed, expanded, name, extra = LOCAL_HEADER.unpack(
        snapshot.read(LOCAL_HEADER.size))
    if 0xffffffff in (packed, expanded):
        raise BadZipFile("ZIP64 local member is unsupported")
    if (magic, flags, method, crc, packed, expanded) != (
        b"PK\x03\x04", info.flag_bits, info.compress_type, info.CRC, info.compress_size, info.file_size
    ):
        raise BadZipFile("local and central archive member headers disagree")
    snapshot.seek(name + extra, os.SEEK_CUR)


def verified_member_bytes(source, info):
    remaining = info.compress_size

    def read_compressed():
        nonlocal remaining
        chunk = source.read(min(remaining, CHUNK))
        if remaining and not chunk:
            raise BadZipFile("truncated compressed archive member")
        remaining -= len(chunk)
        return chunk

    budget = info.file_size
    crc = 0
    inflater = zlib.decompressobj(-zlib.MAX_WBITS) if info.compress_type == ZIP_DEFLATED else None
    while remaining or (inflater is not None and not inflater.eof):
        if inflater is None:
            data = read_compressed()
        else:
            compressed = inflater.unconsumed_tail or read_compressed()
            data = inflater.decompress(compressed, min(CHUNK, budget + 1))
            if not data and not compressed and not inflater.eof:
                raise BadZipFile("compressed archive member has no Deflate end")
            if inflater.eof and (remaining or inflater.unused_data or inflater.unconsumed_tail):
                raise BadZipFile("compressed bytes follow the Deflate end")
        if len(data) > budget:
            raise BadZipFile("decoded member exceeds its declared size")
        budget -= len(data)
        crc = zlib.crc32(data, crc)
        if data:
            yield data
    if budget:
        raise BadZipFile("decoded member is smaller than its declared size")
    if crc != info.CRC:
        raise BadZipFile("archive member CRC does not match")


def unpack_member(snapshot, candidate, member_limit):
    with ZipFile(snapshot) as feed:
        info = selected_member(feed)
        if info.file_size > member_limit:
            raise ValueError("the member exceeds its byte limit")
        seek_payload(snapshot, feed, info)
        checksum = sha256()
        with candidate.open("xb") as output:
            for chunk in verified_member_bytes(snapshot, info):
                output.write(chunk)
                checksum.update(chunk)
    return dict(member=MEMBER, bytes=info.file_size, sha256=checksum.hexdigest())


def require_separate_destination(destination, *sources):
    resolved = destination.resolve()
    if any(source.resolve() == resolved or (destination.exists() and source.samefile(destination))
           for source in sources):
        raise ValueError("the destination must differ from all local inputs")


def publish_verified_candidate(checker, candidate, member_sha, destination, expected_checker_sha):
    with TemporaryDirectory(prefix="mizume-catalog-checker-") as work:
        executable = Path(work) / "gtfs-stop-query"
        checksum = sha256()
        copied = 0
        with open(checker, "rb", buffering=0, opener=open_nonblocking) as source:
            info = os.fstat(source.fileno())
            if not S_ISREG(info.st_mode) or not info.st_mode & 0o111:
                raise ValueError("the checker must be a regular executable file")
            with executable.open("xb") as output:
                for chunk in bounded_chunks(source, info.st_size, "checker"):
                    output.write(chunk)
                    checksum.update(chunk)
                    copied += len(chunk)
        if copied != info.st_size:
            raise ValueError("the checker changed size while being copied")
        checker_sha = checksum.hexdigest()
        if expected_checker_sha is not None and checker_sha != expected_checker_sha:
            raise ValueError("the checker does not match the approved SHA-256")
        executable.chmod(0o700)
        checked = run([executable, candidate, "-"], stdin=DEVNULL,
                      stdout=PIPE, stderr=PIPE, timeout=30, check=False)
        if checked.returncode != 0 or checked.stdout or checked.stderr:
            message = checked.stderr.decode("utf-8", errors="replace").strip()
            raise ValueError(f"gtfs-stop-query refused the candidate ({checked.returncode}): {message[:300]}")
    if not S_ISREG(candidate.lstat().st_mode) or digest(candidate) != member_sha:
        raise ValueError("the checker did not preserve the verified catalog bytes")
    os.replace(candidate, destination)
    return dict(checker_sha256=checker_sha, checker_matches_approval=expected_checker_sha is not None)


def publish(archive, expected_sha256, checker, destination, *, archive_limit, member_limit,
            checker_sha256=None):
    if member_limit < 0:
        raise ValueError("the member byte limit must be nonnegative")
    require_separate_destination(destination, archive, checker)
    with TemporaryDirectory(dir=destination.parent, prefix=".mizume-stop-catalog-") as work:
        candidate = Path(work) / MEMBER
        with verified_snapshot(archive, expected_sha256, max_bytes=archive_limit) as snapshot:
            member = unpack_member(snapshot, candidate, member_limit)
        acceptance = publish_verified_candidate(checker, candidate, member["sha256"],
                                                destination, checker_sha256)
        return dict(archive_sha256=expected_sha256, **member, **acceptance)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("expected_sha256")
    parser.add_argument("checker", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--archive-limit", type=int, required=True)
    parser.add_argument("--member-limit", type=int, required=True)
    parser.add_argument("--checker-sha256", help="approved digest from the checker's publication receipt")
    args = parser.parse_args()
    try:
        result = publish(args.archive, args.expected_sha256, args.checker.resolve(strict=True), args.destination,
                         archive_limit=args.archive_limit, member_limit=args.member_limit,
                         checker_sha256=args.checker_sha256)
    except (BadZipFile, zlib.error, OSError, RuntimeError, SubprocessError, ValueError) as failure:
        print(json.dumps(dict(error=str(failure))), file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
