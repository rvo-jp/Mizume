"""Read one approved MBTA catalog over HTTPS without downloading the complete ZIP."""

from argparse import ArgumentParser
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from benchmarks.files.https_ranges import ApprovedObject, RangeReader

from .catalog_member_pin import FIXED
from .prepare_stop_catalog import (
    LOCAL_HEADER, MEMBER, publish_verified_candidate, require_separate_destination, selected_member, unpack_member,
)


ARCHIVES = (
    ("20250521", 22004282, '"ec2c838682229da3231a6e67fc77d23a-3"'),
    ("20261120", 19260088, '"8ca5683fd947e348e51e0538809a096f-3"'),
)
TAIL_BYTES = 65558
MAX_BODY_BYTES = 1024 * 1024


class ArchiveSpans:
    def __init__(self, size):
        self.size = size
        self.position = 0
        self.spans = {}

    def seek(self, offset, whence=os.SEEK_SET):
        base = {os.SEEK_SET: 0, os.SEEK_CUR: self.position, os.SEEK_END: self.size}[whence]
        if base + offset < 0:
            raise OSError("negative archive position")
        self.position = base + offset
        return self.position

    def tell(self):
        return self.position

    def seekable(self):
        return True

    def read(self, count=-1):
        begin = self.position
        end = self.size if count < 0 else min(self.size, begin + count)
        if end <= begin:
            return b""
        for offset, payload in self.spans.items():
            if offset <= begin and end <= offset + len(payload):
                self.position = end
                return payload[begin - offset:end - offset]
        raise ValueError(f"no approved remote span covers {begin}..{end}")


def publish_remote(source, member_sha, limit, checker, output, *, checker_sha256=None):
    day, size, etag = source
    approved = ApprovedObject(f"https://cdn.mbtace.com/archive/{day}.zip", etag, size)
    require_separate_destination(output, checker)
    with TemporaryDirectory(dir=output.parent, ignore_cleanup_errors=True) as pending:
        work = Path(pending)
        transport = RangeReader(approved, work, limit=MAX_BODY_BYTES, seconds=15)
        archive = ArchiveSpans(size)
        tail = size - TAIL_BYTES
        archive.spans[tail] = transport.read_at(tail, TAIL_BYTES)
        with ZipFile(archive) as feed:
            info = selected_member(feed)
            if info.file_size != limit:
                raise ValueError("the remote member's declared size differs")
            # Only the selected ASCII name can match. The local extra area is at most 65535 bytes.
            start = info.header_offset
            end = min(size, start + LOCAL_HEADER.size + len(MEMBER) + 65535 + info.compress_size)
        archive.spans[start] = transport.read_at(start, end - start)
        candidate = work / MEMBER
        report = unpack_member(archive, candidate, limit)
        if report["sha256"] != member_sha:
            raise ValueError("decoded member does not match the approved SHA-256")
        acceptance = publish_verified_candidate(checker, candidate, member_sha, output, checker_sha256)
    return dict(url=approved.url, etag=etag, archive_bytes=size, ranges=[[tail, size], [start, end]],
                body_bytes=MAX_BODY_BYTES - transport.remaining, **report, **acceptance)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("checker", type=lambda value: Path(value).resolve(strict=True))
    parser.add_argument("--checker-sha256", help="approved digest from the checker's publication receipt")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-catalog-http-") as work:
        output = Path(work) / MEMBER
        reports = [publish_remote(source, sha, limit, args.checker, output, checker_sha256=args.checker_sha256)
                   for source, (_, sha, limit) in zip(ARCHIVES, FIXED)]
        print(json.dumps(dict(inputs=reports), indent=2))


if __name__ == "__main__":
    main()
