"""Exercise the checked ZIP publisher with two fixed MBTA editions and a live client."""

from argparse import ArgumentParser
import json
from pathlib import Path
from subprocess import run
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from zipfile import ZipFile

from .catalog_rollover import catalog, digest, expected, request, session

old_sha = "0080c5e7b934984d11c077e80a7f9e4fd1e69fa26436de70ac9051b3897b94a8"
next_sha = "10b653ec53ade63049ec8606451edc4a864c2216a8e3f76fc5c59d907909faf2"


def publisher(args, path, hash_, dest, member_limit=None):
    with ZipFile(path) as zip_:
        info = zip_.getinfo("stops.txt")
    archive_bytes = path.stat().st_size
    command = [sys.executable, "-m", "benchmarks.files.gtfs_calendar.prepare_stop_catalog",
               path, hash_, args.check_binary, dest, "--archive-limit", str(archive_bytes),
               "--member-limit", str(info.file_size if member_limit is None else member_limit)]
    if args.checker_sha256 is not None:
        command.extend(("--checker-sha256", args.checker_sha256))
    start = perf_counter()
    result = run(command, cwd=args.source, capture_output=True, timeout=30)
    return result, perf_counter() - start


def main():
    parser = ArgumentParser(description=__doc__)
    for field in ("source", "check_binary", "old_zip", "next_zip"):
        parser.add_argument(field, type=lambda value: Path(value).resolve(strict=True))
    parser.add_argument("--checker-sha256")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-archive-handoff-") as work:
        folder = Path(work)
        active = folder / "stops.txt"
        old, old_member_sha = catalog(args.old_zip, old_sha, folder / "old-reference.txt")
        new, new_member_sha = catalog(args.next_zip, next_sha, folder / "next-reference.txt")
        first, prev_time = publisher(args, args.old_zip, old_sha, active)
        assert first.returncode == 0 and not first.stderr, first
        assert digest(active) == old_member_sha
        changes = sorted(key for key in old.keys() & new.keys() if old[key] != new[key])
        absent = "!absent!"
        assert absent not in old and absent not in new
        queries = sorted(old.keys() | new.keys() | {absent})
        with session(args.check_binary, active) as running:
            key = changes[0]
            assert request(running, key) == expected(old, key)
            with ZipFile(args.next_zip) as zip_:
                short = zip_.getinfo("stops.txt").file_size - 1
            failed, _ = publisher(args, args.next_zip, next_sha, active, short)
            assert failed.returncode == 1 and not failed.stdout and b"member exceeds" in failed.stderr, failed
            assert digest(active) == old_member_sha
            second, next_time = publisher(args, args.next_zip, next_sha, active)
            assert second.returncode == 0 and not second.stderr, second
            assert digest(active) == new_member_sha
            with session(args.check_binary, active) as refreshed:
                for key in queries:
                    assert (request(running, key), request(refreshed, key)) == (expected(old, key), expected(new, key)), key
        assert not list(folder.glob(".mizume-stop-catalog-*"))
        if args.checker_sha256 is not None:
            for accepted in (first, second):
                receipt = json.loads(accepted.stdout)
                assert receipt["checker_sha256"] == args.checker_sha256
                assert receipt["checker_matches_approval"] is True
        print(json.dumps(dict(checker_sha256=digest(args.check_binary), previous=dict(
            archive_bytes=args.old_zip.stat().st_size, seconds=prev_time, **json.loads(first.stdout)),
            next=dict(archive_bytes=args.next_zip.stat().st_size, seconds=next_time, **json.loads(second.stdout)),
            denied_member_limit=short, kept_previous_on_failure=True, renamed=len(changes), queries_per_view=len(queries),
            observations=2 * len(queries)), indent=2))


if __name__ == "__main__":
    main()
