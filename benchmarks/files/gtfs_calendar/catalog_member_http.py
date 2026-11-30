"""Read one approved MBTA catalog over HTTPS without downloading the complete ZIP."""

from argparse import ArgumentParser
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import ZipFile

from .catalog_member_pin import FIXED
from .mbta_import import digest
from .prepare_stop_catalog import LOCAL_HEADER, MEMBER, accept_candidate, selected_member, unpack_member


ARCHIVES = (
    ("20250521", 22004282, '"ec2c838682229da3231a6e67fc77d23a-3"'),
    ("20261120", 19260088, '"8ca5683fd947e348e51e0538809a096f-3"'),
)
TAIL_BYTES = 65558
MAX_BODY_BYTES = 1024 * 1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPEN = build_opener(NoRedirect())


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


def fetch_window(url, etag, size, start, stop):
    length = stop - start
    if not 0 <= start < stop <= size or length > MAX_BODY_BYTES:
        raise ValueError("invalid range")
    expected = f"bytes {start}-{stop - 1}/{size}"
    request = Request(url, headers={
        "Range": f"bytes={start}-{stop - 1}", "If-Match": etag, "Accept-Encoding": "identity",
    })
    with OPEN.open(request, timeout=15) as reply:
        if (reply.status != 206 or reply.url != url or reply.headers.get("ETag") != etag
                or reply.headers.get("Content-Range") != expected
                or reply.headers.get("Content-Encoding", "identity").lower() != "identity"
                or reply.headers.get("Transfer-Encoding") is not None
                or reply.headers.get_all("Content-Length") != [str(length)]):
            raise ValueError("unexpected range response")
        payload = reply.read(length + 1)
        if len(payload) != length:
            raise ValueError("the range was truncated")
        return payload


def publish_remote(source, member_sha, limit, checker, output):
    day, size, etag = source
    url = f"https://cdn.mbtace.com/archive/{day}.zip"
    archive = ArchiveSpans(size)
    tail = size - TAIL_BYTES
    archive.spans[tail] = fetch_window(url, etag, size, tail, size)
    with ZipFile(archive) as feed:
        info = selected_member(feed)
        if info.file_size != limit:
            raise ValueError("the remote member's declared size differs")
        # Only the selected ASCII name can match. The local extra area is at most 65535 bytes.
        start = info.header_offset
        end = min(size, start + LOCAL_HEADER.size + len(MEMBER) + 65535 + info.compress_size)
    if TAIL_BYTES + end - start > MAX_BODY_BYTES:
        raise ValueError("the windows exceed the run's transfer budget")
    archive.spans[start] = fetch_window(url, etag, size, start, end)

    with TemporaryDirectory(dir=output.parent) as pending:
        candidate = Path(pending) / MEMBER
        report = unpack_member(archive, candidate, limit)
        if report["sha256"] != member_sha:
            raise ValueError("decoded member does not match the approved SHA-256")
        accept_candidate(checker, candidate, output)
    return dict(url=url, etag=etag, archive_bytes=size, ranges=[[tail, size], [start, end]],
                body_bytes=TAIL_BYTES + end - start, **report)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("checker", type=lambda value: Path(value).resolve(strict=True))
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-catalog-http-") as work:
        output = Path(work) / MEMBER
        reports = [publish_remote(source, sha, limit, args.checker, output)
                   for source, (_, sha, limit) in zip(ARCHIVES, FIXED)]
        print(json.dumps(dict(checker_sha256=digest(args.checker), inputs=reports), indent=2))


if __name__ == "__main__":
    main()
