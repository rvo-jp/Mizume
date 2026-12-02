"""Grade a native HTTPS client against real PMTiles ranges and a keepalive server."""
import argparse
import gzip
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import resource
import signal
import ssl
from subprocess import DEVNULL, run
from threading import Thread
from time import sleep

from benchmarks.files.pmtiles_vector_properties.compare import grade
from benchmarks.files.pmtiles_vector_properties.prove_native import BOSTON_RANGES
from benchmarks.files.pmtiles_vector_properties.real import BASEMAP, BASEMAP_TILE_SHA


ETAG = '"approved-fixture"'
RANGES = [f"bytes={offset}-{offset+size-1}" for offset, size, _, _ in BOSTON_RANGES]


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def handle(self):
        try:
            super().handle()
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError):
            pass

    def do_GET(self):
        requested = self.headers.get("Range")
        self.server.observed.append((requested, self.client_address[1], self.headers.get("If-Match")))
        if self.path != "/tile" or requested not in self.server.payload or self.headers.get("If-Match") != ETAG:
            self.send_response(412)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        offset, body = self.server.payload[requested]
        if requested == RANGES[0] and self.server.mode == "outside_tile_section":
            # Leave the directory contents intact and narrow the declared tile section.
            body = body[:64] + (1).to_bytes(8, "little") + body[72:]
        length = len(body)
        mode = self.server.mode if requested == RANGES[-1] or self.server.mode == "cumulative_delay" else "ok"
        try:
            self.respond(mode, offset, body, length)
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError):
            self.close_connection = True

    def respond(self, mode, offset, body, length):
        if mode in ("redirect", "precondition"):
            self.send_response(302 if mode == "redirect" else 412)
            self.send_header("Location", "/tile")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if mode == "stall":
            sleep(0.6)
        if mode == "cumulative_delay":
            sleep(0.25)
        self.send_response(206)
        self.send_header("ETag", '"changed"' if mode == "different_tag" else ETAG)
        if mode == "duplicate_tag":
            self.send_header("ETag", ETAG)
        if mode == "malformed_name":
            self.send_header("bad field", "unrecognized")
        start = offset + (mode == "different_range")
        extent = BASEMAP.size + (mode == "different_extent")
        self.send_header("Content-Range", f"bytes {start}-{start+length-1}/{extent}")
        if mode != "no_length":
            self.send_header("Content-Length", str(length + (mode == "bigger_length")))
        if mode == "transfer_encoding":
            self.send_header("Transfer-Encoding", "chunked")
        if mode == "wrong_encoding":
            self.send_header("Content-Encoding", "gzip")
        if mode in ("no_length", "truncated"):
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        if mode == "truncated":
            body = body[:-1]
        if mode == "bad_crc":
            body = damaged(body)
        self.wfile.write(body)


def damaged(compressed):
    return compressed[:-8] + bytes([compressed[-8] ^ 1]) + compressed[-7:]


def limit_output():
    signal.signal(signal.SIGXFSZ, signal.SIG_DFL)
    resource.setrlimit(resource.RLIMIT_FSIZE, (7, 7))


def check(binary, captures, work):
    work.mkdir()
    certificate, private_key = work / "ca.pem", work / "key.pem"
    run(["openssl", "req", "-x509", "-nodes", "-newkey", "rsa:2048", "-days", "1",
         "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
         "-keyout", private_key, "-out", certificate], stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL,
        check=True, timeout=15)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate, keyfile=private_key)
    chunks = {}
    for requested, (offset, size, name, pin) in zip(RANGES, BOSTON_RANGES, strict=True):
        contents = (captures / name).read_bytes()
        assert len(contents) == size and sha256(contents).hexdigest() == pin, name
        chunks[requested] = offset, contents
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.socket = context.wrap_socket(server.socket, server_side=True)
        server.payload, server.mode, server.observed = chunks, "ok", []
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"https://127.0.0.1:{server.server_port}/tile"
        target = work / "published.jsonl"

        def invoke(*options, destination=target, approved=BASEMAP_TILE_SHA, trusted=True, layer="pois", **kwargs):
            server.observed.clear()
            ca = ["--ca", certificate] if trusted else []
            args = [binary, url, ETAG, str(BASEMAP.size), destination, "12", "1239", "1514", approved,
                    layer, "elevation", "sint", *ca, *options]
            return run(args, capture_output=True, env={"PATH": ""}, timeout=8, **kwargs)

        try:
            connections = {}
            for label, options in (("reuse", ()), ("fresh", ("--no-reuse",))):
                result = invoke(*options)
                assert result.returncode == 0 and not result.stderr, result
                observed = json.loads(result.stdout)
                assert [r for r, _, _ in server.observed] == RANGES
                assert all(tag == ETAG for _, _, tag in server.observed)
                sockets = len({port for _, port, _ in server.observed})
                assert sockets == observed["connections"] == (1 if label == "reuse" else 3), observed
                assert observed["received_bytes"] == sum(size for _, size, _, _ in BOSTON_RANGES)
                score = grade(gzip.decompress(chunks[RANGES[-1]][1]), "pois", "elevation", target)
                connections[label] = observed | {"accepted_connections_as_seen_by_server": sockets,
                                                 "report_sha256": score["report_sha256"]}
            assert connections["reuse"]["report_sha256"] == connections["fresh"]["report_sha256"]

            assert target.stat().st_size > 7
            preserved = target.read_bytes(), target.stat().st_ino
            failures = {}
            for mode in ("different_tag", "duplicate_tag", "different_range", "different_extent", "malformed_name", "no_length",
                         "bigger_length", "wrong_encoding", "transfer_encoding", "truncated", "redirect", "precondition",
                         "bad_crc", "stall", "cumulative_delay"):
                server.mode = mode
                wait = {"stall": "350", "cumulative_delay": "650"}.get(mode)
                options = ("--timeout-ms", wait) if wait else ()
                approved = sha256(damaged(chunks[RANGES[-1]][1])).hexdigest() if mode == "bad_crc" else BASEMAP_TILE_SHA
                refused = invoke(*options, approved=approved)
                assert refused.returncode == 65 and not refused.stdout, (mode, refused)
                assert (target.read_bytes(), target.stat().st_ino) == preserved
                assert [item[0] for item in server.observed] == RANGES
                failures[mode] = refused.stderr.decode().strip()
            server.mode = "outside_tile_section"
            refused = invoke()
            assert refused.returncode == 65 and not refused.stdout, refused
            assert [item[0] for item in server.observed] == RANGES[:2]
            assert (target.read_bytes(), target.stat().st_ino) == preserved
            failures["outside_tile_section"] = refused.stderr.decode().strip()
            server.mode = "ok"
            for mode, params, status in (
                ("wrong_sha", {"approved": "0" * 64}, 65),
                ("tls_trust", {"trusted": False}, 65),
                ("invalid_query_utf8", {"layer": b"\xff"}, 65),
                ("output_write_limit", {"preexec_fn": limit_output}, 74),
            ):
                refused = invoke(**params)
                assert refused.returncode == status and not refused.stdout, (mode, refused)
                assert (target.read_bytes(), target.stat().st_ino) == preserved
                if mode == "invalid_query_utf8":
                    assert not server.observed
                failures[mode] = refused.stderr.decode().strip()
            assert not list(work.glob(".mizume-mvt.*"))
            return {"executable_sha256": sha256(binary.read_bytes()).hexdigest(),
                    "range_offsets_and_lengths": [list(row[:2]) for row in BOSTON_RANGES],
                    "controls": connections, "independent_report": score,
                    "preservation_cases": failures}
        finally:
            server.shutdown()
            thread.join(timeout=3)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("binary", "captures", "work"):
        parser.add_argument(key, type=lambda name: Path(name).resolve())
    print(json.dumps(check(**vars(parser.parse_args())), indent=2))
