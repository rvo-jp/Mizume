"""Observe connect and response-header deadlines in pinned upstream uv releases."""

from argparse import ArgumentParser
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import socket
from subprocess import PIPE, Popen, run
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from zipfile import ZipFile


RELEASES = {
    "0.9.30": "03a5d9ec7f7d588446b2ec226d13ff6300055e55365eca8f3fab39f342b0e805",
    "0.10.0": "82d4b99dc6ea686695b5ee142ceba03dd3e3eda2b414e94215ab7bce94972fbb",
}
CONNECT = 1
READ = 4
UPLOAD_READ = 2
BASE_SETTINGS = {
    "UV_HTTP_CONNECT_TIMEOUT": CONNECT,
    "UV_HTTP_TIMEOUT": READ,
    "UV_UPLOAD_HTTP_TIMEOUT": UPLOAD_READ,
}


def unpack(root, archives, version, checksum):
    archive = archives / f"uv-{version}.tar.gz"
    if sha256(archive.read_bytes()).hexdigest() != checksum:
        raise ValueError(f"unexpected release archive: {archive}")
    checkout = root / version
    checkout.mkdir()
    run(["tar", "-xzf", archive, "--strip-components=1", "-C", checkout], check=True)
    binary = checkout / "uv"
    release = run([binary, "--version"], capture_output=True, text=True, check=True).stdout.split()
    assert release[:2] == ["uv", version], release
    return binary


def observe(root, binary, operation, url_options, protocol, prefix, settings):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(8)
        port = listener.getsockname()[1]
        url = f"{protocol}://127.0.0.1:{port}/fixture/"
        env = dict(PATH=os.defpath, NO_PROXY="*", UV_PYTHON_DOWNLOADS="never", UV_HTTP_RETRIES="0")
        env.update({name: str(value) for name, value in settings.items() if value is not None})
        args = [binary, "--no-config", *operation, "--no-cache"]
        for option in url_options:
            args.extend((option, url))
        started = monotonic()
        with Popen(args, cwd=root, env=env, stdout=PIPE, stderr=PIPE, text=True) as process:
            try:
                connection, _ = listener.accept()
                with connection, connection.makefile("rb") as request:
                    connection.settimeout(2)
                    assert request.read(len(prefix)) == prefix
                    ready = monotonic()
                    stdout, stderr = process.communicate(timeout=8)
                    finished = monotonic()
            finally:
                if process.poll() is None:
                    process.kill()
    assert not stdout and "operation timed out" in stderr, (stdout, stderr)
    return dict(seconds=round(finished - started, 3), wait_seconds=round(finished - ready, 3),
                exit_code=process.returncode, connect_error="(Connect)" in stderr)


def make_wheel(root):
    wheel = root / "mizume_fixture-0.0.0-py3-none-any.whl"
    metadata = "mizume_fixture-0.0.0.dist-info"
    with ZipFile(wheel, "w") as archive:
        archive.writestr(f"{metadata}/METADATA", "Metadata-Version: 2.1\nName: mizume-fixture\nVersion: 0.0.0\n\n")
        archive.writestr(f"{metadata}/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n\n")
        archive.writestr(f"{metadata}/RECORD", "")
    return wheel


def prepare_workflows(root):
    venv = root / "venv"
    run([sys.executable, "-m", "venv", "--without-pip", venv], check=True)
    install = ["pip", "install", "--python", venv / "bin/python", "--dry-run", "mizume-fixture"]
    publish = ["publish", "--trusted-publishing", "never", "--no-attestations",
               "--username", "local", "--password", "dummy", make_wheel(root)]
    return {
        "index": (install, ("--index-url",), b"GET ", READ),
        "publish": (publish, ("--publish-url",), b"POST ", UPLOAD_READ),
        "publish_check": ([*publish, "--dry-run"], ("--publish-url", "--check-url"), b"GET ", UPLOAD_READ),
    }


def observe_phase(root, binary, workflow, phase, settings):
    operation, url_options, method, _ = workflow
    protocol, prefix = {"tls_handshake": ("https", b"\x16"), "response_headers": ("http", method)}[phase]
    return observe(root, binary, operation, url_options, protocol, prefix, settings)


def observe_workflow(root, binary, workflow):
    return {phase: observe_phase(root, binary, workflow, phase, BASE_SETTINGS)
            for phase in ("tls_handshake", "response_headers")}


def matches_deadline(observation, seconds):
    return seconds - 0.1 <= observation["wait_seconds"] <= seconds + 0.9


def study(root, archives):
    workflows = prepare_workflows(root)
    results = {}
    for version, checksum in RELEASES.items():
        binary = unpack(root, archives, version, checksum)
        rows = {}
        for name, workflow in workflows.items():
            observed = observe_workflow(root, binary, workflow)
            read_timeout = workflow[-1]
            uses_connect_limit = version == "0.10.0"
            handshake_timeout = CONNECT if uses_connect_limit else read_timeout
            expected_exit = 1 if name == "publish_check" else 2
            for phase, seconds, connect_error in (
                ("tls_handshake", handshake_timeout, uses_connect_limit), ("response_headers", read_timeout, False),
            ):
                observation = observed[phase]
                assert observation["exit_code"] == expected_exit, observation
                assert observation["connect_error"] == connect_error, observation
                assert matches_deadline(observation, seconds), observation
            rows[name] = observed
        results[version] = rows
    return dict(system=platform.system(), arch=platform.machine(), python=platform.python_version(),
                connect_seconds=CONNECT, read_seconds=READ, upload_read_seconds=UPLOAD_READ, results=results)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-uv-timeouts-") as path:
        result = study(Path(path).resolve(), args.archives.resolve())
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
