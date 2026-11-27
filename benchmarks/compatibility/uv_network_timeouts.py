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


RELEASES = {
    "0.9.30": "03a5d9ec7f7d588446b2ec226d13ff6300055e55365eca8f3fab39f342b0e805",
    "0.10.0": "82d4b99dc6ea686695b5ee142ceba03dd3e3eda2b414e94215ab7bce94972fbb",
}
CONNECT = 1
READ = 4
PHASES = {"tls_handshake": ("https", b"\x16"), "response_headers": ("http", b"GET ")}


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


def observe(root, binary, python, protocol, prefix):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(8)
        port = listener.getsockname()[1]
        url = f"{protocol}://127.0.0.1:{port}/simple/"
        env = dict(PATH=os.environ["PATH"], NO_PROXY="*", UV_PYTHON_DOWNLOADS="never",
                   UV_HTTP_CONNECT_TIMEOUT=str(CONNECT), UV_HTTP_TIMEOUT=str(READ), UV_HTTP_RETRIES="0")
        args = [binary, "--no-config", "pip", "install", "--no-cache", "--python", python,
                "--dry-run", "--index-url", url, "mizume-fixture"]
        started = monotonic()
        with Popen(args, cwd=root, env=env, stdout=PIPE, stderr=PIPE, text=True) as process:
            try:
                connection, _ = listener.accept()
                with connection, connection.makefile("rb") as request:
                    connection.settimeout(2)
                    assert request.read(len(prefix)) == prefix
                    stdout, stderr = process.communicate(timeout=8)
                    seconds = monotonic() - started
            finally:
                if process.poll() is None:
                    process.kill()
    assert process.returncode == 2 and not stdout and "operation timed out" in stderr, (stdout, stderr)
    return dict(seconds=round(seconds, 3), exit_code=process.returncode, connect_error="(Connect)" in stderr)


def study(root, archives):
    venv = root / "venv"
    run([sys.executable, "-m", "venv", "--without-pip", venv], check=True)
    python = venv / "bin/python"
    results = {}
    for version, checksum in RELEASES.items():
        binary = unpack(root, archives, version, checksum)
        rows = {}
        for phase, (protocol, prefix) in PHASES.items():
            observation = observe(root, binary, python, protocol, prefix)
            uses_connect_limit = version == "0.10.0" and phase == "tls_handshake"
            assert observation["connect_error"] == uses_connect_limit, observation
            if uses_connect_limit:
                assert CONNECT - 0.1 <= observation["seconds"] < READ - 0.5, observation
            else:
                assert READ - 0.1 <= observation["seconds"], observation
            rows[phase] = observation
        results[version] = rows
    return dict(system=platform.system(), arch=platform.machine(), python=platform.python_version(),
                connect_seconds=CONNECT, read_seconds=READ, results=results)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-uv-timeouts-") as path:
        result = study(Path(path).resolve(), args.archives.resolve())
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
