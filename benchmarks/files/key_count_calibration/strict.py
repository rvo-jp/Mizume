"""Compare equivalent strict file-to-file counts on the published CSV data."""

from argparse import ArgumentParser
from collections import Counter
import csv
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from shutil import copyfileobj
from statistics import median
from subprocess import run
from tempfile import TemporaryDirectory

from benchmarks.files.gtfs_calendar.mbta_import import verified_archive

from .__main__ import check


def expected(source):
    with source.open(encoding="utf-8-sig", newline="") as file:
        counts = Counter(row["stop_id"] for row in csv.DictReader(file, strict=True))
    output = StringIO(newline="")
    csv.writer(output, quoting=csv.QUOTE_NONNUMERIC).writerows(sorted(counts.items()))
    return output.getvalue().encode(), f'{{"counted":{sum(counts.values())}}}\n'.encode()


def validations(work, programs):
    rejected = {
        "quote_in_unquoted_field": (b'id,stop_id\n1,z\n2,a"b\n', 3),
        "inconsistent_column_count": (b'id,stop_id\n1,"a\r\nb"\n2,c,extra\n', 3),
        "duplicate_column": (b'id,stop_id,stop_id\n1,a,b\n', 1),
        "limit_reached": (b'id,stop_id\n' + b"".join(f"{i},k{i}\n".encode() for i in range(8193)), None),
    }
    valid = work / "quoted.csv"
    valid.write_bytes('id,stop_id\r\n1,"a""b"\r\n2,"a\r\nb"\r\n3,"x\ty"\r\n4,東京\r\n5,"東京"'.encode())
    payload, report = expected(valid)
    for name, program in programs:
        output = work / (name + ".csv")
        successful = run([program, valid, output, "stop_id"], capture_output=True, timeout=12)
        if (successful.returncode, successful.stdout, successful.stderr) != (0, report, b""):
            raise ValueError((name, successful))
        if output.read_bytes() != payload:
            raise ValueError((name, "the quoted key changed"))
        for label, (source, record) in rejected.items():
            invalid = work / "invalid.csv"
            invalid.write_bytes(source)
            result = run([program, invalid, output, "stop_id"], capture_output=True, timeout=12)
            if (result.returncode != 65 or result.stdout
                    or json.loads(result.stderr) != {"error": label, "record": record}
                    or output.read_bytes() != payload):
                raise ValueError((name, label, result))
    return ["quoting_newlines_tabs_and_unicode", *rejected]


def trial(work, feeds, programs):
    trials, medians = [], {}
    controls = validations(work, programs)
    for index, (archive, checksum) in enumerate(feeds):
        source = work / f"stop-times-{index}.csv"
        with verified_archive(Path(archive), checksum) as zipped:
            with zipped.open("stop_times.txt") as original, source.open("xb") as target:
                copyfileobj(original, target)
        payload, report = expected(source)
        checksum_output = sha256(payload).hexdigest()
        output = work / "published.csv"
        variants = {name: [] for name, _ in programs}
        for attempt in range(8):
            ordered = list(reversed(programs)) if attempt % 2 else programs
            for name, program in ordered:
                receipt = check(name, [program, source, output, "stop_id"], report)
                if output.read_bytes() != payload:
                    raise ValueError((name, archive, "the published data changed"))
                if attempt != 0:
                    receipt["output_sha256"] = checksum_output
                    variants[name].append(receipt)
                    trials.append(dict(archive_sha256=checksum, attempt=attempt, **receipt))
        medians[checksum] = {
            label: {key: median(row[key] for row in values)
                    for key in ("wall_seconds", "cpu_seconds", "max_rss_bytes")}
            for label, values in variants.items()
        }
    return {"matched_controls": controls, "medians": medians, "trials": trials}


def main():
    parser = ArgumentParser(description=__doc__)
    for name in ("mizume", "rust"):
        parser.add_argument("--" + name, required=True, type=lambda p: Path(p).resolve(strict=True))
    parser.add_argument("--feed", nargs=2, metavar=("ARCHIVE", "SHA256"), action="append", required=True)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="csv-key-count-strict-") as directory:
        data = trial(Path(directory).resolve(), args.feed, [("mizume",args.mizume), ("rust",args.rust)])
    print(json.dumps(data, indent=2))


if __name__ == "__main__":
    main()
