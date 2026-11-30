"""Check one production-style catalog update from an independent CSV client."""

from argparse import ArgumentParser
from contextlib import contextmanager
import csv
from hashlib import file_digest, sha256
from io import StringIO
import json
from os import replace
from pathlib import Path
from select import select
from subprocess import PIPE, Popen, run
from tempfile import TemporaryDirectory
from time import monotonic

from .stop_time_diff import verified_archive


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def catalog(archive, expected, output):
    with verified_archive(archive, expected) as feed:
        source = feed.read("stops.txt")
    output.write_bytes(source)
    with output.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream, strict=True)
        names = {}
        for row in rows:
            key = row["stop_id"]
            if not key or key in names:
                raise ValueError(f"invalid or duplicate catalog key {key!r}")
            names[key] = row["stop_name"]
    return names, sha256(source).hexdigest()


def request(child, stop):
    row = StringIO()
    csv.writer(row, lineterminator="\n").writerow([stop])
    child.stdin.write(row.getvalue().encode())
    deadline = monotonic() + 5
    reply = bytearray()
    while not reply.endswith(b"\n"):
        if not select([child.stdout], [], [], max(0, deadline - monotonic()))[0]:
            raise TimeoutError(f"no complete reply to {stop!r} with the input still open")
        chunk = child.stdout.read(4096)
        if not chunk or len(reply) + len(chunk) > 4096:
            raise ValueError(f"incomplete or oversized reply to {stop!r}")
        reply.extend(chunk)
    parsed = list(csv.reader([reply.decode()], strict=True))
    if len(parsed) != 1 or len(parsed[0]) != 2:
        raise ValueError(f"invalid reply to {stop!r}")
    return parsed[0]


@contextmanager
def session(binary, source):
    with Popen([binary, source, "-"], stdin=PIPE, stdout=PIPE, stderr=PIPE, bufsize=0) as child:
        try:
            yield child
            child.stdin.close()
            if child.wait(timeout=5) or child.stdout.read() or child.stderr.read():
                raise ValueError("unexpected status or output after the last response")
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)


def expected(names, key):
    if key not in names:
        return ["missing", ""]
    name = names[key]
    return ["found", name] if name else ["unnamed", ""]


def check(binary, old_input, new_input, work):
    active = work / "stops.txt"
    candidate = work / "next.txt"
    old, old_hash = catalog(*old_input, active)
    new, new_hash = catalog(*new_input, candidate)
    shared = old.keys() & new.keys()
    renamed = sorted(key for key in shared if old[key] != new[key])
    removed, added = old.keys() - new.keys(), new.keys() - old.keys()
    affected = renamed or sorted(removed | added)
    if not affected:
        raise ValueError("use catalog versions with a difference visible to the client")
    probe = affected[0]
    keys = sorted(old.keys() | new.keys())
    missing = "__mizume_missing_stop__"
    if missing in keys:
        raise ValueError("missing-key control is present in a catalog")
    keys.append(missing)

    with session(binary, active) as previous:
        assert request(previous, probe) == expected(old, probe)
        with session(binary, candidate) as preview:
            for key in keys:
                assert request(preview, key) == expected(new, key), (key, "preview")
        replace(candidate, active)
        with session(binary, active) as updated:
            assert request(updated, probe) == expected(new, probe)
            for key in keys:
                assert request(previous, key) == expected(old, key), (key, "previous")
                assert request(updated, key) == expected(new, key), (key, "updated")

        candidate.write_text("stop_id,stop_name\n1,First\n1,Duplicate\n")
        refused = run([binary, candidate, "-"], input=b"1\n", capture_output=True, timeout=5)
        assert refused.returncode == 65 and not refused.stdout
        assert json.loads(refused.stderr) == {
            "error": "duplicate_stop_id", "table": "stops", "record": None,
        }
        assert digest(active) == new_hash
        assert request(previous, probe) == expected(old, probe)
    assert expected(old, probe) != expected(new, probe)
    return {
        "binary_sha256": digest(binary),
        "initial": {"archive_sha256": old_input[1], "stops_sha256": old_hash, "stops": len(old)},
        "updated": {"archive_sha256": new_input[1], "stops_sha256": new_hash, "stops": len(new)},
        "renamed": len(renamed), "removed": len(removed), "added": len(added),
        "probe": {"key": probe, "initial": expected(old, probe), "updated": expected(new, probe)},
        "queries_per_complete_pass": len(keys), "complete_passes": 3,
        "duplicate_candidate_rejected_without_replacement": True,
    }


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=lambda path: Path(path).resolve(strict=True))
    parser.add_argument("--before", required=True, nargs=2, metavar=("ARCHIVE", "SHA256"))
    parser.add_argument("--after", required=True, nargs=2, metavar=("ARCHIVE", "SHA256"))
    args = parser.parse_args()
    old, new = ((Path(path).resolve(strict=True), expected_hash) for path, expected_hash in (args.before, args.after))
    with TemporaryDirectory(prefix="mizume-catalog-update-") as directory:
        print(json.dumps(check(args.binary, old, new, Path(directory)), indent=2))


if __name__ == "__main__":
    main()
