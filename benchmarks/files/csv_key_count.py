"""Run the published CSV aggregation on fixed MBTA inputs and grade every group."""

from argparse import ArgumentParser
from collections import Counter
import csv
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from shutil import copyfileobj
from subprocess import run
from tempfile import TemporaryDirectory
from time import monotonic

from benchmarks.files.components import publish_component
from benchmarks.files.gtfs_calendar.mbta_import import verified_archive
from benchmarks.support import ROOT


COMPONENT = ROOT / "apps/csv-key-count/count.component.json"


def compare(source, program, column):
    with source.open(encoding="utf-8-sig", newline="") as input_file:
        counts = Counter(row[column] for row in csv.DictReader(input_file, strict=True))
    expected = StringIO(newline="")
    csv.writer(expected, quoting=csv.QUOTE_NONNUMERIC).writerows(sorted(counts.items()))
    encoded = expected.getvalue().encode("utf-8")
    start = monotonic()
    actual = run([program, source, "-", column], capture_output=True, timeout=30)
    seconds = monotonic() - start
    if actual.returncode != 0 or actual.stderr or actual.stdout != encoded:
        raise ValueError(f"{source.name}/{column}: {actual.returncode} {actual.stderr[:500]!r}")
    return {
        "keys": len(counts), "records": sum(counts.values()),
        "output_sha256": sha256(encoded).hexdigest(), "wall_seconds": seconds,
    }


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=lambda value: Path(value).resolve(strict=True))
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-csv-key-count-") as temporary:
        work = Path(temporary).resolve()
        receipt = publish_component(args.binary, work / "count.spg.json", COMPONENT)
        program = work / COMPONENT.parent.name
        figures = {}
        with verified_archive(args.archive, args.sha256) as archive:
            for table, column in (("stop_times", "stop_id"), ("trips", "service_id")):
                source = work / (table + ".txt")
                with archive.open(source.name) as original, source.open("xb") as target:
                    copyfileobj(original, target)
                figures[table] = {"column": column, **compare(source, program, column)}
    print(json.dumps({
        "archive_sha256": args.sha256,
        "artifact_sha256": receipt["artifact"]["sha256"],
        "retained_native_requirements": len(receipt["verified_requirements"]),
        "comparisons": figures,
    }, indent=2))


if __name__ == "__main__":
    main()
