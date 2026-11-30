"""Compare GTFS stops and service-day seconds against the imported interval values."""

import csv
import os
from pathlib import Path
import re
from shutil import copyfileobj
from subprocess import run
from tempfile import TemporaryDirectory


TIME = re.compile(r"([0-9]+):([0-5][0-9]):([0-5][0-9])")
ORDINAL = re.compile(r"[0-9]+")


def seconds(text):
    if text == "":
        return None
    match = None if text is None else TIME.fullmatch(text)
    if match is None:
        raise ValueError(f"invalid GTFS service time: {text!r}")
    hours, minutes, second = map(int, match.groups())
    value = hours * 3600 + minutes * 60 + second
    if value > (2**63 - 1) // 1_000_000:
        raise ValueError(f"service time exceeds DuckDB's interval range: {text!r}")
    return value


def append_stop_times(source, output):
    with TemporaryDirectory(prefix="sort-stops-", dir=output.parent) as temporary:
        unsorted = Path(temporary) / "source.tsv"
        previous = None
        ordered = True
        count = 0
        overnight = [0, 0]
        blanks = [0, 0]
        with source.open(encoding="utf-8-sig", newline="") as handle, \
                unsorted.open("x", encoding="utf-8", newline="\n") as spool:
            reader = csv.DictReader(handle, strict=True)
            fields = ("trip_id", "stop_sequence", "stop_id", "arrival_time", "departure_time")
            if any(field not in (reader.fieldnames or ()) for field in fields):
                raise ValueError("missing required stop_times columns")
            for number, row in enumerate(reader, 2):
                trip, ordinal, stop = (row[field] for field in fields[:3])
                if (not trip or not ordinal or stop is None or not ORDINAL.fullmatch(ordinal)
                        or any(c in trip or c in stop for c in "\t\r\n")):
                    raise ValueError(f"invalid stop identity at record {number}")
                key = trip, int(ordinal)
                ordered &= previous is None or previous <= key
                previous = key
                try:
                    times = [seconds(row[field]) for field in fields[3:]]
                except ValueError as error:
                    raise ValueError(f"stop_times record {number}: {error}") from error
                arrival, departure = ("" if value is None else str(value) for value in times)
                spool.write(f"stop\t{trip}\t{key[1]}\t{stop}\t{arrival}\t{departure}\n")
                for index, value in enumerate(times):
                    if value is None:
                        blanks[index] += 1
                    elif value >= 86400:
                        overnight[index] += 1
                count += 1
        with output.open("ab") as handle:
            if ordered:
                with unsorted.open("rb") as source:
                    copyfileobj(source, handle)
            else:
                run(["sort", "-s", "-t", "\t", "-k2,2", "-k3,3n", unsorted], stdout=handle,
                    env={**os.environ, "LC_ALL": "C"}, timeout=120, check=True)
    return {"rows": count, "already_ordered": ordered, "times_at_or_after_midnight": overnight,
            "missing_times": blanks}
