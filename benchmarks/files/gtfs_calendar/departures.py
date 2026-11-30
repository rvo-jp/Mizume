"""Check the fixed-schedule, ordinary boarding view against its GTFS source."""

from argparse import ArgumentParser
import asyncio
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from .mbta_import import unpack
from .stream_compare import compare_streams


DEADLINE_SECONDS = 180


def compare_departures(raw, database, importer, node, *, scratch, timeout=DEADLINE_SECONDS):
    reference = [sys.executable, "-m", "benchmarks.files.gtfs_calendar.departure_reference", raw]
    extractor = Path(__file__).with_name("departure_query.cjs")
    with TemporaryDirectory(prefix="departure-query-", dir=scratch) as temporary:
        work = Path(temporary)
        candidate = [node, extractor, importer, database, work]
        start = monotonic()
        result = asyncio.run(compare_streams(reference, candidate, timeout=timeout, scratch=work))
        result["comparison_seconds"] = monotonic() - start
        profile = work / "profile.json"
        if result["status"] in {"matched", "data_mismatch"}:
            result["duckdb"] = json.loads(profile.read_text())
    return result


def main():
    parser = ArgumentParser(description=__doc__)
    for name in ("archive", "database", "importer", "node"):
        parser.add_argument("--" + name, type=lambda value: Path(value).resolve(strict=True), required=True)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-departures-") as temporary:
        scratch = Path(temporary)
        raw = scratch / "feed"
        unpack(args.archive, raw, args.sha256)
        result = compare_departures(raw, args.database, args.importer, args.node, scratch=scratch)
    print(json.dumps(result, indent=2))
    return int(result["status"] != "matched")


if __name__ == "__main__":
    raise SystemExit(main())
