"""Read exact byte ranges from one approved HTTPS representation."""

from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
from subprocess import DEVNULL, PIPE, run
from time import monotonic
from urllib.parse import urlsplit


class RangeError(ValueError):
    pass


class ApprovalStale(RangeError):
    pass


@dataclass(frozen=True)
class ApprovedObject:
    url: str
    etag: str
    size: int

    def __post_init__(self):
        parsed = urlsplit(self.url)
        if (parsed.scheme != "https" or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.fragment or any(ord(character) <= 32 for character in self.url)):
            raise RangeError("expected one approved HTTPS URL")
        if not re.fullmatch(r'"[\x21\x23-\x7e]*"', self.etag):
            raise RangeError("expected one strong ETag")
        if not 0 < self.size < (1 << 63):
            raise RangeError("invalid approved object size")


class RangeReader:
    def __init__(self, source, work, *, limit, seconds, curl="curl"):
        if limit <= 0 or not 0 < seconds <= 60:
            raise RangeError("invalid transfer budget or deadline")
        version = run([curl, "--disable", "--version"], stdin=DEVNULL, stdout=PIPE, check=True, timeout=5)
        match = re.match(rb"curl (\d+)\.(\d+)\.", version.stdout)
        if not match or tuple(map(int, match.groups())) < (8, 4):
            raise RangeError("curl 8.4 or later is required for the response size limit")
        self.source = source
        self.curl = curl
        self.body = Path(work) / "range-body"
        self.remaining = limit
        self.deadline = monotonic() + seconds
        self.windows = []

    def read_at(self, offset, length):
        stop = offset + length
        if not 0 <= offset < stop <= self.source.size or length > self.remaining:
            raise RangeError("range exceeds the approved object or transfer budget")
        seconds = self.deadline - monotonic()
        if seconds <= 0:
            raise RangeError("range operation exceeded its deadline")
        self.remaining -= length
        selection = f"{offset}-{stop - 1}"
        result = run([
            self.curl, "--disable", "--silent", "--show-error", "--globoff", "--fail",
            "--proto", "=https", "--max-time", str(seconds), "--max-filesize", str(length),
            "--header", f"If-Match: {self.source.etag}", "--header", "Accept-Encoding: identity",
            "--range", selection, "--output", self.body, "--write-out", "%{response_code}\n%{header_json}",
            "--url", self.source.url,
        ], stdin=DEVNULL, capture_output=True, timeout=seconds)
        code, _, raw_headers = result.stdout.partition(b"\n")
        if result.returncode == 22 and code == b"412":
            raise ApprovalStale("approved HTTPS representation is no longer available")
        if result.returncode != 0:
            raise RangeError(f"HTTPS range transfer failed (curl {result.returncode})")
        headers = json.loads(raw_headers)
        if (code != b"206" or headers.get("etag") != [self.source.etag]
                or headers.get("content-range") != [f"bytes {selection}/{self.source.size}"]
                or [item.lower() for item in headers.get("content-encoding", ["identity"])] != ["identity"]
                or "transfer-encoding" in headers or headers.get("content-length") != [str(length)]):
            raise RangeError("response does not match the approved range")
        data = self.body.read_bytes()
        if len(data) != length:
            raise RangeError("response length differs from the approved range")
        self.windows.append(dict(offset=offset, length=length, sha256=sha256(data).hexdigest()))
        return data
