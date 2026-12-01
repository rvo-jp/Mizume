"""Replay pinned PMTiles over HTTPS and malformed responses on a loopback origin."""

import argparse
from contextlib import contextmanager
from gzip import compress
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import ssl
from struct import pack_into
from subprocess import CalledProcessError, DEVNULL, TimeoutExpired, check_output, run
from tempfile import TemporaryDirectory
from threading import Thread
from time import sleep
from types import SimpleNamespace
from unittest.mock import patch

from benchmarks.files.https_ranges import ApprovalStale, ApprovedObject, RangeError, RangeReader
from benchmarks.files.pmtiles_graph_directory.construction import fixture
from benchmarks.files.pmtiles_graph_directory.extract_https import TileSteps, choose_tile, extract
from benchmarks.files.pmtiles_graph_directory.range_plan import HEADER_BYTES
from benchmarks.files.png_chunks import controls

TERRARIUM = ApprovedObject(
    "https://r2-public.protomaps.com/protomaps-sample-datasets/terrarium_z9.pmtiles",
    '"be1fc804b09a44928671424779b251e8-114"',
    30543645671,
)
TERRARIUM_SHA256 = "7209e9e1ac306e14ea9d172e5cd13306b794d779d4c1c5dfbe3d505c7cf40d46"
ETAG = '"range-replay"'
BEFORE = b"previous accepted output"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        source = self.server
        selection = self.headers.get("Range")
        source.requests.append([self.path, selection, self.headers.get("If-Match"),
                                self.headers.get("Accept-Encoding")])
        start, stop = map(int, re.fullmatch(r"bytes=(\d+)-(\d+)", selection).groups())
        data = source.data[start:stop + 1]
        mode = source.mode if len(source.requests) == 3 else "ok"
        content_range = f"bytes {start}-{stop}/{len(source.data)}"
        if mode == "wrong_range":
            content_range = f"bytes {start + 1}-{stop + 1}/{len(source.data)}"
        if mode == "wrong_extent":
            content_range = f"bytes {start}-{stop}/{len(source.data) + 1}"
        if mode == "timeout":
            sleep(1.0)

        code = {"whole_object": 200, "redirect": 302, "precondition": 412, "unsupported": 416}.get(mode, 206)
        self.send_response(code)
        if mode != "missing_etag":
            tag = {"stale_etag": '"different"', "weak_etag": 'W/' + ETAG}.get(mode, ETAG)
            self.send_header("ETag", tag)
            if mode == "duplicate_etag":
                self.send_header("ETag", tag)
        self.send_header("Content-Range", content_range)
        if mode == "redirect":
            self.send_header("Location", "/different")
        if mode == "encoded":
            self.send_header("Content-Encoding", "gzip")
        if mode in ("chunked", "oversize_chunked"):
            self.send_header("Transfer-Encoding", "chunked")
            if mode == "oversize_chunked":
                data += bytes(65536)
            data = f"{len(data):x}\r\n".encode() + data + b"\r\n0\r\n\r\n"
        else:
            length = len(source.data) if mode == "whole_object" else len(data)
            self.send_header("Content-Length", str(length))
        self.end_headers()
        if mode == "truncated":
            data = data[:-1]
        if mode == "bad_png":
            data = data[:-1] + bytes([data[-1] ^ 1])
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError):
            pass


@contextmanager
def loopback(work, archive):
    certificate = work / "certificate.pem"
    key = work / "key.pem"
    run(["openssl", "req", "-x509", "-nodes", "-newkey", "rsa:2048", "-days", "1",
         "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
         "-keyout", key, "-out", certificate],
        stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL, check=True, timeout=15)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate, keyfile=key)
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.socket = context.wrap_socket(server.socket, server_side=True)
        server.data = archive
        server.mode = "ok"
        server.requests = []
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            origin = ApprovedObject(f"https://127.0.0.1:{server.server_port}/tile", ETAG, len(archive))
            with patch.dict(os.environ, {"CURL_CA_BUNDLE": str(certificate), "NO_PROXY": "127.0.0.1"}):
                yield server, origin
        finally:
            server.shutdown()
            thread.join(timeout=3)


def check_loopback(library, png_export, work):
    png = controls()["valid"]
    assert len(png) < 128
    leaf = compress(bytes([1, 0, 1, len(png), 1]), mtime=0)
    archive = fixture(bytes([1, 0, 0, len(leaf), 1]), tile=png, leaf=leaf)
    destination = work / "output.png"
    expected = sha256(png).hexdigest()
    with loopback(work, archive) as (server, source):
        conditions = {}
        for case in (
            "ok", "stale_etag", "missing_etag", "weak_etag", "duplicate_etag",
            "wrong_extent", "wrong_range", "whole_object", "redirect", "precondition",
            "unsupported", "truncated", "encoded", "chunked", "oversize_chunked",
            "timeout", "bad_png", "wrong_png_pin",
        ):
            server.mode = case
            server.requests.clear()
            destination.write_bytes(BEFORE)
            pin = "0" * 64 if case == "wrong_png_pin" else expected
            seconds = 0.55 if case == "timeout" else 5
            try:
                receipt = extract(library, png_export, source, destination, (0, 0, 0),
                                  expected=pin, seconds=seconds)
            except (CalledProcessError, RangeError, TimeoutExpired) as error:
                assert case != "ok", error
                if case == "precondition":
                    assert isinstance(error, ApprovalStale), error
                if case == "bad_png":
                    assert isinstance(error, CalledProcessError) and error.cmd[0] == png_export, error
                if case == "wrong_png_pin":
                    assert str(error) == "validated PNG differs from its expected SHA-256", error
                if case == "oversize_chunked":
                    assert str(error) == "HTTPS range transfer failed (curl 63)", error
                assert destination.read_bytes() == BEFORE, case
            else:
                assert case == "ok" and receipt["sha256"] == expected
                assert destination.read_bytes() == png
            assert len(server.requests) == 3, (case, server.requests)
            assert all((path, tag, encoding) == ("/tile", ETAG, "identity")
                       for path, _, tag, encoding in server.requests), server.requests
            conditions[case] = True
        server.requests.clear()
        try:
            extract(library, png_export, source, destination, (32, 0, 0))
        except RangeError:
            assert not server.requests and destination.read_bytes() == BEFORE
        else:
            raise AssertionError("invalid coordinate reached the origin")
        conditions["invalid_coordinates_no_request"] = True

        server.mode = "oversize_chunked"
        server.requests.clear()
        network = RangeReader(source, work, limit=3, seconds=5)
        network.read_at(0, 1)
        network.read_at(1, 1)
        try:
            network.read_at(2, 1)
        except RangeError as error:
            assert str(error) == "HTTPS range transfer failed (curl 63)", error
            assert not network.body.exists() or network.body.stat().st_size <= 1
            assert network.remaining == 0
        else:
            raise AssertionError("unbounded response was accepted")
        conditions["unknown_length_body_is_bounded"] = True

        recursive = bytes([1, 0, 0, 25, 1])
        folder = compress(recursive, mtime=0)
        assert len(folder) == 25
        server.mode = "ok"
        server.requests.clear()
        server.data = fixture(recursive, tile=png, leaf=folder)
        updated = ApprovedObject(source.url, source.etag, len(server.data))
        try:
            extract(library, png_export, updated, destination, (0, 0, 0))
        except RangeError as error:
            assert str(error) == "PMTiles directory depth exceeds the supported profile", error
            assert len(server.requests) == 4 and destination.read_bytes() == BEFORE
        else:
            raise AssertionError("directory traversal exceeded the request budget")
        conditions["fifth_directory_not_requested"] = True

        server.requests.clear()
        shifted = bytearray(archive) + bytes(16384)
        pack_into("<Q", shifted, 8, 16384)
        server.data = shifted
        updated = ApprovedObject(source.url, source.etag, len(server.data))
        try:
            extract(library, png_export, updated, destination, (0, 0, 0))
        except RangeError as error:
            assert str(error) == "root directory is outside the initial PMTiles window", error
            assert len(server.requests) == 1 and destination.read_bytes() == BEFORE
        else:
            raise AssertionError("out-of-profile root reached the origin")
        conditions["root_outside_initial_window"] = True

        server.requests.clear()
        server.data = archive
        server.mode = "ok"
        unsafe_output = work / "changes-output"
        unsafe_output.write_text('#!/bin/sh\ncp "$1" "$2" && printf "?" | dd of="$2" bs=1 conv=notrunc 2>/dev/null\n')
        unsafe_output.chmod(0o700)
        try:
            extract(library, unsafe_output, source, destination, (0, 0, 0))
        except RangeError as error:
            assert str(error) == "PNG verifier did not preserve the selected bytes", error
            assert len(server.requests) == 3 and destination.read_bytes() == BEFORE
        else:
            raise AssertionError("modified output was accepted without a separate expected digest")
        conditions["checker_changes_unpinned_output"] = True
    return conditions


def verify_local(library, samples):
    steps = TileSteps(library)
    results = {}
    for archive, z, x, y, digest in samples:
        windows = []

        with Path(archive).open("rb") as source:
            extent = os.fstat(source.fileno()).st_size

            def read_at(offset, length):
                assert 0 <= offset < offset + length <= extent
                payload = os.pread(source.fileno(), length, offset)
                assert len(payload) == length
                windows.append([offset, length])
                return payload

            reader = SimpleNamespace(source=SimpleNamespace(size=extent), read_at=read_at)
            index = steps.tile_index(int(z), int(x), int(y))
            image = choose_tile(steps, reader, index, first_window=HEADER_BYTES)
        assert sha256(image).hexdigest() == digest
        assert windows[0] == [0, HEADER_BYTES]
        results[Path(archive).name] = dict(bytes=len(image), sha256=digest, windows=windows,
                                            total_read=sum(length for _, length in windows))
    return results


def verify(library, png_export, pmtiles, local):
    with TemporaryDirectory(prefix="mz-pmtiles-https-") as name:
        work = Path(name)
        remote = extract(library, png_export, TERRARIUM, work / "terrain.png", (9, 511, 0),
                         expected=TERRARIUM_SHA256, seconds=30)
        assert [(r["offset"], r["length"]) for r in remote["windows"]] == [
            (0, 16384), (845782, 3328), (30543560756, 84915),
        ]
        assert remote["downloaded"] == 104627
        official = check_output([pmtiles, "tile", TERRARIUM.url, "9", "511", "0"], timeout=30)
        assert official == (work / "terrain.png").read_bytes()
        conditions = check_loopback(library, png_export, work)
    return dict(remote=remote, independent_go_sha256=sha256(official).hexdigest(), loopback=conditions,
                local=verify_local(library, local))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for parameter in ("library", "png_export", "pmtiles"):
        parser.add_argument(parameter, type=lambda value: Path(value).resolve())
    parser.add_argument("--local", nargs=5, action="append", default=[],
                        metavar=("ARCHIVE", "Z", "X", "Y", "TILE_SHA256"))
    args = parser.parse_args()
    print(json.dumps(verify(**vars(args)), indent=2))
