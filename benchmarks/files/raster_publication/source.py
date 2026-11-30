"""Fixed Sentinel-2 scenes and bounded readers for the comparison."""

from dataclasses import dataclass
from hashlib import sha256
import io
import os
from pathlib import PurePosixPath
from stat import S_ISREG
from urllib.request import HTTPRedirectHandler, Request, build_opener


@dataclass(frozen=True)
class Asset:
    url: str
    size: int
    etag: str


def asset(scene, band, size, etag):
    origin = "https://sentinel-cogs.s3.us-west-2.amazonaws.com/sentinel-s2-l2a-cogs"
    return Asset(f"{origin}/10/S/FH/2025/7/{scene}/{band}.tif", size, '"' + etag + '"')


SCENES = {
    "S2B_10SFH_20250712_0_L2A": (
        (234236151, "b2a0fe532d64c94fb70572e00894dc35-28"),
        (241327435, "700a04ca313e8088bf920fc92cb2c54f-29"),
        (3425537, "c69e9ac163d535e642af3dfc27163ec2"),
    ),
    "S2A_10SFH_20250709_1_L2A": (
        (234666634, "44756d33977a5f6a9bd8fde6e861d008-28"),
        (241566176, "f4412fec2e7242aab094b948daf5ef9d-29"),
        (3582036, "f0f2a70dd922fe93e3f50147dd055490"),
    ),
}
BANDS = ("B04", "B08", "SCL")

# Facts checked against both the STAC Item and the independently read GeoTIFF headers.
ORIGIN = (600000, 4300020)
EPSG = 32610
TILE_SIDE = 10980
SCALE = 1 / 10000
DN_OFFSET = 1000
OFFSET = -DN_OFFSET * SCALE
APPROVED_CLASSES = (4, 5, 6)
NODATA = 255
MAX_PIXELS = 1024 * 1024


def read_regular_file(path, limit):
    def nonblocking(name, flags):
        return os.open(name, flags | os.O_NONBLOCK)

    with open(path, "rb", buffering=0, opener=nonblocking) as stream:
        info = os.fstat(stream.fileno())
        if not S_ISREG(info.st_mode) or not 0 < info.st_size <= limit:
            raise ValueError(f"input must be a regular file no longer than {limit} bytes")
        data = stream.read(info.st_size + 1)
        if len(data) != info.st_size:
            raise ValueError("input size changed while reading")
        return data


@dataclass(frozen=True)
class Window:
    x: int
    y: int
    width: int
    height: int

    def validate(self):
        integers = (self.x, self.y, self.width, self.height)
        if any(type(value) is not int or value < 0 or value % 2 for value in integers) or not self.width or not self.height:
            raise ValueError("the rectangle must have nonnegative even coordinates and positive even sides")
        if self.x + self.width > TILE_SIDE or self.y + self.height > TILE_SIDE:
            raise ValueError("the rectangle is outside the shared raster grid")
        if self.width * self.height > MAX_PIXELS:
            raise ValueError("the rectangle exceeds the pixel limit")

    def for_band(self, band):
        if band == "SCL":
            return Window(self.x // 2, self.y // 2, self.width // 2, self.height // 2)
        return self

    @property
    def transform(self):
        return 10, 0, ORIGIN[0] + 10 * self.x, 0, -10, ORIGIN[1] - 10 * self.y


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


HTTP = build_opener(NoRedirect())


class RangeInput(io.RawIOBase):
    """Seekable stream with a fixed remote object and capped, cached response bodies."""

    def __init__(self, source, budget, *, offline=False):
        if budget <= 0:
            raise ValueError("the range budget must be positive")
        super().__init__()
        self.source = source
        self.name = PurePosixPath(source.url).name
        self.size = source.size
        self.budget = budget
        self.offline = offline
        self.position = 0
        self.ranges = []
        self._contents = {}

    @property
    def received(self):
        return sum(item["stop"] - item["start"] for item in self.ranges)

    def reopen(self, name, mode="rb"):
        if name != self.name or mode not in ("r", "rb"):
            raise FileNotFoundError(name)
        stream = RangeInput(self.source, self.budget, offline=self.offline)
        stream.ranges = self.ranges
        stream._contents = self._contents
        return stream

    def seekable(self):
        return True

    def readable(self):
        return True

    def tell(self):
        return self.position

    def seek(self, offset, whence=io.SEEK_SET):
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self.position, io.SEEK_END: self.source.size}[whence]
        if base + offset < 0:
            raise OSError("negative source offset")
        self.position = base + offset
        return self.position

    def load_approved(self, folder, ranges):
        if not self.offline:
            raise ValueError("approved ranges require offline mode")
        for row in ranges:
            start, stop = row["start"], row["stop"]
            if (type(start) is not int or type(stop) is not int
                    or not 0 <= start < stop <= self.source.size
                    or stop - start > self.budget - self.received):
                raise ValueError("invalid approved source range")
            payload = read_regular_file(folder / f"{start}-{stop}.bin", stop - start)
            if len(payload) != stop - start or sha256(payload).hexdigest() != row["sha256"]:
                raise ValueError("an approved range differs from the checked bytes")
            self._contents[start, stop] = payload
            self.ranges.append(row)

    def save_received(self, folder):
        folder.mkdir()
        for (start, stop), payload in self._contents.items():
            with (folder / f"{start}-{stop}.bin").open("xb") as output:
                output.write(payload)

    def fetch(self, start, stop):
        if self.offline:
            raise ValueError(f"no approved source range covers {start}..{stop}")
        length = stop - start
        if not 0 <= start < stop <= self.source.size or length > self.budget - self.received:
            raise ValueError("the source byte budget cannot cover the range")
        request = Request(self.source.url, headers={
            "Range": f"bytes={start}-{stop - 1}",
            "If-Match": self.source.etag,
            "Accept-Encoding": "identity",
        })
        expected_range = f"bytes {start}-{stop - 1}/{self.source.size}"
        with HTTP.open(request, timeout=30) as reply:
            if (reply.status != 206 or reply.url != self.source.url
                    or reply.headers.get("ETag") != self.source.etag
                    or reply.headers.get("Content-Range") != expected_range
                    or reply.headers.get_all("Content-Length") != [str(length)]
                    or reply.headers.get("Transfer-Encoding") is not None
                    or reply.headers.get("Content-Encoding", "identity").lower() != "identity"):
                raise ValueError(f"wrong response to {expected_range}")
            payload = reply.read(length)
        if len(payload) != length:
            raise ValueError("truncated response")
        self.ranges.append(dict(start=start, stop=stop, sha256=sha256(payload).hexdigest()))
        self._contents[start, stop] = payload
        return payload

    def read(self, length=-1):
        if self.closed:
            raise ValueError("the source is closed")
        start = self.position
        stop = self.source.size if length < 0 else min(start + length, self.source.size)
        if stop <= start:
            return b""
        for (offset, end), payload in self._contents.items():
            if offset <= start and stop <= end:
                result = payload[start - offset:stop - offset]
                break
        else:
            # Small IFD and table reads share a window. Large tile reads are fetched at their exact size.
            if stop - start <= 16384 and min(start + 16384, self.source.size) - start <= self.budget - self.received:
                result = self.fetch(start, min(start + 16384, self.source.size))[:stop - start]
            else:
                result = self.fetch(start, stop)
        self.position = stop
        return result

    def readinto(self, buffer):
        data = self.read(len(buffer))
        buffer[:len(data)] = data
        return len(data)
