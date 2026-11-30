"""Check whether another MBTA release requires edits to the approved ingest policy."""

from argparse import ArgumentParser
import csv
from io import TextIOWrapper
import json
from pathlib import Path
from subprocess import SubprocessError
import sys
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

from .fare_products import prepare_fares
from .mbta_import import ARCHIVE_SHA256, sort_shapes_in_aggregate, unpack, verified_archive
from .shape_publication import publish, source_observations
from .stop_times import append_stop_times


def headers(archive, sha256):
    result = {}
    with verified_archive(archive, sha256) as feed:
        for name in feed.namelist():
            with feed.open(name) as source:
                with TextIOWrapper(source, "utf-8-sig", newline="") as text:
                    result[name] = next(csv.reader(text, strict=True))
    return result


def run_update(args, directory):
    previous = headers(args.approved, ARCHIVE_SHA256)
    raw = directory / "feed"
    unpack(args.archive, raw, args.sha256)
    current = {}
    for file in sorted(raw.iterdir()):
        with file.open(encoding="utf-8-sig", newline="") as text:
            current[file.name] = next(csv.reader(text, strict=True))
    changes = {
        name: {"before": previous.get(name), "after": current.get(name)}
        for name in sorted(previous.keys() | current.keys())
        if previous.get(name) != current.get(name)
    }
    report = {"archive_sha256": args.sha256, "tables_with_changed_headers": changes}
    if changes:
        return dict(report, status="review_required")
    expected = directory / "source-values.tsv"
    point_count, exception_count, service_days = source_observations(raw, expected)
    importer = directory / "ordered"
    sort_shapes_in_aggregate(args.importer, importer)
    destination = args.output or directory / "checked.duckdb"
    fare_input = directory / "fare-products.csv" if args.fare_checker else None
    fare_count = 0
    if fare_input is not None:
        fare_count = prepare_fares(args.fare_checker, raw / "fare_products.txt", fare_input, expected)
        report["source_fares"] = fare_count
    stop_times = 0
    if args.stop_time_projector:
        report["source_stop_times"] = append_stop_times(args.stop_time_projector, raw / "stop_times.txt", expected)
        stop_times = report["source_stop_times"]["rows"]
    result = publish(args, importer, raw, expected, destination,
                     point_count + exception_count + service_days + fare_count + stop_times,
                     fare_input=fare_input, include_stop_times=args.stop_time_projector is not None)
    return dict(report, source_points=point_count, source_exceptions=exception_count,
                source_service_days=service_days, **result)


def main():
    parser = ArgumentParser(description=__doc__)
    for name in ("approved", "archive", "importer", "node", "verifier"):
        parser.add_argument("--" + name, required=True, type=lambda p: Path(p).resolve(strict=True))
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--fare-checker", type=lambda p: Path(p).resolve(strict=True),
                        help="check and preserve USD fare products as exact minor units")
    parser.add_argument("--stop-time-projector", type=lambda p: Path(p).resolve(strict=True),
                        help="use a published gtfs-stop-times to verify stop identifiers and elapsed seconds")
    parser.add_argument("--output", type=Path,
                        help="DuckDB file to replace after validation; omit for a rehearsal")
    args = parser.parse_args()
    try:
        if args.output is not None:
            destination = args.output
            args.output = destination.parent.resolve(strict=True) / destination.name
            inputs = [args.approved, args.archive, args.node, args.verifier]
            inputs.extend(path for path in (args.fare_checker, args.stop_time_projector) if path is not None)
            if args.output in inputs or (
                args.output.exists() and any(args.output.samefile(path) for path in inputs)
            ):
                raise ValueError("the output must not overwrite a program or input archive")
        with TemporaryDirectory(prefix="mizume-gtfs-update-") as work:
            result = run_update(args, Path(work))
    except (BadZipFile, csv.Error, OSError, StopIteration, SubprocessError, ValueError) as error:
        print(json.dumps({"status": "failed", "error": str(error)}), file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0 if result["status"] == "published" else 1


if __name__ == "__main__":
    sys.exit(main())
