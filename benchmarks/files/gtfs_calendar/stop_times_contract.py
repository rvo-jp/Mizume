"""Compare GTFS stops and service-day seconds against the imported interval values."""

from argparse import ArgumentParser
import csv
import json
import os
from pathlib import Path
import re
from shutil import copyfile, copyfileobj
from subprocess import run
from tempfile import TemporaryDirectory
from time import perf_counter

from .mbta_import import digest


TIME = re.compile(r"([0-9]+):([0-5][0-9]):([0-5][0-9])")
ORDINAL = re.compile(r"[0-9]+")


def seconds(text):
    if text == "":
        return ""
    match = None if text is None else TIME.fullmatch(text)
    if match is None:
        raise ValueError(f"invalid GTFS service time: {text!r}")
    hours, minutes, second = map(int, match.groups())
    value = hours * 3600 + minutes * 60 + second
    if value > (2**63 - 1) // 1_000_000:
        raise ValueError(f"service time exceeds DuckDB's interval range: {text!r}")
    return str(value)


def write_source(source, output):
    with TemporaryDirectory(prefix="sort-stops-", dir=output.parent) as temporary:
        unsorted = Path(temporary) / "source.tsv"
        previous = None
        ordered = True
        count = 0
        overnight = [0, 0]
        blanks = [0, 0]
        with source.open(encoding="utf-8-sig", newline="") as handle, \
                unsorted.open("x", encoding="utf-8", newline="\n") as spool:
            for number, row in enumerate(csv.DictReader(handle, strict=True), 2):
                trip, ordinal, stop = (row[field] for field in ("trip_id", "stop_sequence", "stop_id"))
                if (not trip or not ordinal or stop is None or not ORDINAL.fullmatch(ordinal)
                        or any(c in trip or c in stop for c in "\t\r\n")):
                    raise ValueError(f"invalid stop identity at record {number}")
                key = trip, int(ordinal)
                ordered &= previous is None or previous < key
                previous = key
                try:
                    times = [seconds(row[key]) for key in ("arrival_time", "departure_time")]
                except ValueError as error:
                    raise ValueError(f"stop_times record {number}: {error}") from error
                spool.write(f"{trip}\t{key[1]}\t{stop}\t{times[0]}\t{times[1]}\n")
                for index, value in enumerate(times):
                    if not value:
                        blanks[index] += 1
                    elif int(value) >= 86400:
                        overnight[index] += 1
                count += 1
        with output.open("xb") as handle:
            if ordered:
                with unsorted.open("rb") as source:
                    copyfileobj(source, handle)
            else:
                run(["sort", "-s", "-t", "\t", "-k1,1", "-k2,2n", unsorted], stdout=handle,
                    env={**os.environ, "LC_ALL": "C"}, timeout=120, check=True)
    return {"rows": count, "already_ordered": ordered, "times_at_or_after_midnight": overnight,
            "missing_times": blanks}


def compare(args, directory):
    expected = directory / "source.tsv"
    started = perf_counter()
    source = write_source(args.source, expected)
    source_seconds = perf_counter() - started
    adapter = Path(__file__).with_name("stop_times_observations.cjs")

    def check(database, output):
        started = perf_counter()
        with output.open("xb") as observed:
            run([args.node, adapter, args.importer, database], stdout=observed, timeout=180, check=True)
        extracted = perf_counter()
        comparison = run([args.verifier, expected, output], capture_output=True, timeout=120, check=False)
        if comparison.returncode not in (0, 1) or comparison.stderr:
            raise ValueError(f"comparison failed: {comparison.stderr!r}")
        receipt = json.loads(comparison.stdout)
        receipt.update(status=comparison.returncode, extract_seconds=extracted - started,
                       compare_seconds=perf_counter() - extracted)
        return receipt

    source_digest = digest(args.database)
    unchanged = check(args.database, directory / "accepted.tsv")
    if unchanged["status"] or unchanged["matched"] != source["rows"] or unchanged["first_difference"] is not None:
        raise ValueError(f"the original database violates the stop-time contract: {unchanged!r}")
    candidate = directory / "candidate.duckdb"
    copyfile(args.database, candidate)
    coercion = run([args.node, adapter, args.importer, candidate, "change-unit"],
                   capture_output=True, timeout=60, check=True)
    when_added = json.loads(coercion.stdout)
    if (not when_added["same_epoch"] or when_added["calendar_day"] == when_added["time_of_day"]
            or when_added["changed"] != 1):
        raise ValueError(f"the control did not reproduce the interval unit difference: {when_added!r}")
    changed = check(candidate, directory / "rejected.tsv")
    if (changed["status"] != 1 or changed["changed"] != 1 or changed["left_only"]
            or changed["right_only"] or digest(args.database) != source_digest):
        raise ValueError(f"the unit change was not isolated: {changed!r}")
    for invalid in ("1 day", "-1:00:00", "26:60:00", "26:00:60", "26:00:01.5", "2562047789:00:00"):
        try:
            seconds(invalid)
        except ValueError:
            continue
        raise ValueError(f"accepted a non-GTFS time {invalid}")
    return {"source": source, "source_seconds": source_seconds, "ordered": unchanged,
            "same_epoch_different_unit": when_added, "changed": changed,
            "original_database_sha256": source_digest}


def main():
    parser = ArgumentParser(description=__doc__)
    for name in ("source", "database", "node", "importer", "verifier"):
        parser.add_argument("--" + name, required=True, type=lambda value: Path(value).resolve(strict=True))
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-stop-times-") as work:
        print(json.dumps(compare(args, Path(work)), indent=2))


if __name__ == "__main__":
    main()
