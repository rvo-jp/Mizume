"""Verify table ingestion and publication without expanding an archive to disk."""

import collections
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import resource
import struct
import subprocess
import sys
import tempfile
import time
import zipfile

import duckdb

HERE = Path(__file__).parent
ARCHIVES = {
    "20250521.zip": "0080c5e7b934984d11c077e80a7f9e4fd1e69fa26436de70ac9051b3897b94a8",
    "20261120.zip": "10b653ec53ade63049ec8606451edc4a864c2216a8e3f76fc5c59d907909faf2",
}
MEMBER = "stop_times.txt"
CAP = 128 * 1024 * 1024
CHUNK = 64 * 1024

def digest_file(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()

def reference(archive):
    with zipfile.ZipFile(archive) as source:
        with source.open(MEMBER) as member:
            approved = hashlib.file_digest(member, "sha256").hexdigest()
        with source.open(MEMBER) as member:
            rows = csv.DictReader(io.TextIOWrapper(member, encoding="utf-8-sig", newline=""))
            counts = collections.Counter(row["stop_id"] for row in rows)
    return approved, counts

def capped_files():
    limit = 64 * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))

def stream(archive, sink):
    digest = hashlib.sha256()
    count = 0
    with zipfile.ZipFile(archive) as source:
        matches = [item for item in source.infolist() if item.filename == MEMBER]
        if len(matches) != 1:
            raise ValueError("member_count")
        item = matches[0]
        if item.file_size > CAP or item.compress_size > 24 * 1024 * 1024:
            raise ValueError("member_limit")
        with source.open(item) as member:
            while block := member.read(CHUNK):
                count += len(block)
                if count > CAP:
                    raise ValueError("expanded_limit")
                digest.update(block)
                sink.write(block)
        if count != item.file_size:
            raise ValueError("length")
    return count, digest.hexdigest()

def saved_result(destination):
    with duckdb.connect(str(destination), read_only=True) as connection:
        return dict(connection.execute("SELECT stop_id, records FROM stop_service_counts").fetchall())

def publish(archive, destination, approved):
    with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
        candidate = Path(directory) / "database.duckdb"
        command = [sys.executable, str(HERE / "import_child.py"), str(candidate)]
        child = subprocess.Popen(command, stdin=subprocess.PIPE, preexec_fn=capped_files)
        started = time.monotonic()
        try:
            with child.stdin:
                count, actual = stream(archive, child.stdin)
        finally:
            child_status = child.wait(timeout=60)
        if actual != approved:
            assert child_status == 0 and candidate.is_file()
            raise ValueError("sha256_mismatch")
        if child_status != 0:
            raise ValueError("consumer_exit")
        candidate_size = candidate.stat().st_size
        if list(candidate.parent.iterdir()) != [candidate]:
            raise ValueError("unexpected_sidecar")
        os.replace(candidate, destination)
        return {"bytes": count, "sha256": actual, "database_bytes": candidate_size,
                "elapsed_seconds": round(time.monotonic() - started, 3)}

def patch_last_crc(source, dest):
    data = bytearray(source.read_bytes())
    with zipfile.ZipFile(source) as archive:
        offset = archive.start_dir
        for item in archive.infolist():
            assert data[offset:offset+4] == b"PK\x01\x02"
            if item.filename == MEMBER:
                checksum, = struct.unpack_from("<I", data, offset + 16)
                struct.pack_into("<I", data, offset + 16, checksum ^ 1)
                break
            widths = struct.unpack_from("<HHH", data, offset + 28)
            offset += 46 + sum(widths)
        else:
            raise ValueError("member name absent")
    dest.write_bytes(data)

def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: replay.py DIRECTORY_WITH_APPROVED_ARCHIVES")
    source_directory = Path(sys.argv[1]).resolve()
    observations = {}
    with tempfile.TemporaryDirectory(prefix="mizume-gtfs-stream-db-") as directory:
        root = Path(directory)
        destination = root / "published.duckdb"
        for name, archive_hash in ARCHIVES.items():
            archive = source_directory / name
            assert archive_hash == digest_file(archive)
            approved, expected = reference(archive)
            recorded = publish(archive, destination, approved)
            assert saved_result(destination) == expected
            observations[name] = recorded | {
                "stops": len(expected), "records": sum(expected.values()), "archive_sha256": archive_hash,
            }
        old = digest_file(destination)
        inode = destination.stat().st_ino
        corrupt = root / "corrupt.zip"
        archive = source_directory / "20261120.zip"
        approved = observations[archive.name]["sha256"]
        patch_last_crc(archive, corrupt)
        for name, source, expected_sha in [
            ("wrong_approval", archive, "0" * 64),
            ("bad_crc_after_streaming", corrupt, approved),
        ]:
            try:
                publish(source, destination, expected_sha)
                raise AssertionError("unexpected publication")
            except (ValueError, zipfile.BadZipFile) as exc:
                assert digest_file(destination) == old and destination.stat().st_ino == inode
                observations[name] = str(exc)
        assert list(sorted(p.name for p in root.iterdir())) == ["corrupt.zip", "published.duckdb"]
    print(json.dumps(observations, indent=2))

if __name__ == "__main__":
    main()
