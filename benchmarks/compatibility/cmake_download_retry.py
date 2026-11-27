"""Replay the retry scope change using official CMake 3.26 and 3.27."""

from argparse import ArgumentParser
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
from subprocess import run
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread


RELEASES = {
    "3.26.0": "9c4634a421458c63ce90cb4152f6663021e045f8d9c481fd949e8b19d562b2bb",
    "3.27.0": "35a5995e27975d0e57742a468c8bfde5152263f2a526313fa9046346957c34be",
}
PAYLOAD = b"mizume-download-retry-fixture\n"
REMOTE_NAME = "fixture.tar"
DEADLINE = 2
CMAKE = "CMake.app/Contents/bin/cmake"
MODES = ("file", "external_project", "fetch_content")
CONDITIONS = ("ready", "timeout_once", "missing_once")


class FixtureHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        with self.server.lock:
            self.server.paths.append(self.path)
            first = len(self.server.paths) == 1
        if first and self.server.condition == "timeout_once":
            self.server.finished.wait(20)
            return
        if first and self.server.condition == "missing_once":
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(PAYLOAD)))
        self.end_headers()
        self.wfile.write(PAYLOAD)

    def log_message(self, format, *args):
        pass


def unpack(root, inputs, version, checksum):
    archive = inputs / f"cmake-{version}-macos.tar.gz"
    if sha256(archive.read_bytes()).hexdigest() != checksum:
        raise ValueError(f"unexpected distribution archive: {archive}")
    extracted = root / version
    extracted.mkdir()
    run(["tar", "-xzf", archive, "--strip-components=1", "-C", extracted], check=True)
    binary = extracted / CMAKE
    description = run([binary, "--version"], check=True, capture_output=True, text=True, timeout=60).stdout
    assert description.splitlines()[0] == f"cmake version {version}", description
    return binary


def execute(binary, source, url, mode):
    env = dict(PATH=os.defpath, NO_PROXY="*")
    if mode == "file":
        script = source / "download.cmake"
        script.write_text(f'file(DOWNLOAD "{url}" "{REMOTE_NAME}" TIMEOUT {DEADLINE} STATUS status)\n'
                          'message(STATUS "fixture-status ${status}")\n')
        result = run([binary, "-P", script], cwd=source, env=env, capture_output=True, text=True, timeout=15)
        status, = re.findall(r"^-- fixture-status (\d+);", result.stdout, re.MULTILINE)
        return result, int(status)

    digest = sha256(PAYLOAD).hexdigest()
    options = f'URL "{url}" URL_HASH SHA256={digest} DOWNLOAD_NO_EXTRACT TRUE TIMEOUT {DEADLINE}'
    settings = "cmake_minimum_required(VERSION 3.26)\nproject(Retry NONE)\n"
    if mode == "external_project":
        settings += ("include(ExternalProject)\n"
                     f'ExternalProject_Add(fixture {options} UPDATE_COMMAND "" CONFIGURE_COMMAND "" '
                     'BUILD_COMMAND "" INSTALL_COMMAND "")\n')
    else:
        settings += (f"include(FetchContent)\nFetchContent_Declare(fixture {options})\n"
                     "FetchContent_Populate(fixture)\n")
    (source / "CMakeLists.txt").write_text(settings)
    build = source / "build"
    result = run([binary, "-S", source, "-B", build], cwd=source, env=env,
                 capture_output=True, text=True, timeout=15)
    if mode == "external_project" and result.returncode == 0:
        result = run([binary, "--build", build], cwd=source, env=env,
                     capture_output=True, text=True, timeout=15)
    return result, None


def trial(binary, source, mode, condition, *, retries_timeout):
    source.mkdir()
    with ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler) as server:
        server.lock, server.finished, server.paths = Lock(), Event(), []
        server.condition = condition
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        host, port = server.server_address
        try:
            result, status = execute(binary, source, f"http://{host}:{port}/{REMOTE_NAME}", mode)
        finally:
            server.finished.set()
            server.shutdown()
            thread.join()
        retried = mode != "file" and condition == "timeout_once" and retries_timeout
        assert server.paths == [f"/{REMOTE_NAME}"] * (2 if retried else 1), (source.name, server.paths, result.stdout, result.stderr)
    verified = [str(path.relative_to(source)) for path in sorted(source.rglob(REMOTE_NAME))
                if path.is_file() and path.read_bytes() == PAYLOAD]
    success = condition == "ready" or retried
    assert bool(verified) == success, result.stderr
    if mode == "file":
        assert result.returncode == 0 and status == {"ready": 0, "missing_once": 22, "timeout_once": 28}[condition]
    else:
        assert (result.returncode == 0) == success, result.stderr
    return dict(requests=len(server.paths), returncode=result.returncode, curl_status=status, verified_files=verified)


def study(root, inputs):
    result = {}
    for version, checksum in RELEASES.items():
        binary = unpack(root, inputs, version, checksum)
        result[version] = {
            mode: {condition: trial(binary, root / f"{version}-{mode}-{condition}", mode, condition,
                                   retries_timeout=version == "3.27.0")
                   for condition in CONDITIONS}
            for mode in MODES
        }
    return result


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-cmake-retry-") as path:
        result = study(Path(path).resolve(), args.archives.resolve())
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
