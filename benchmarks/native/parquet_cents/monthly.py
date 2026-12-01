"""Publish one approved monthly Parquet summary with its input identity."""

import argparse
from datetime import date
from hashlib import sha256
from hmac import compare_digest
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

POLICY = "tlc-yellow-zone-cents-v1"
INPUT_LIMIT = 1 << 30


def copy_and_check(source, snapshot, expected):
    """Independent one-pass staging for the Arrow C++ comparison."""
    digest = sha256()
    length = 0
    with source.open("rb") as incoming, snapshot.open("xb") as saved:
        while block := incoming.read(32768):
            length += len(block)
            if length > INPUT_LIMIT:
                raise ValueError("input exceeds the approved size limit")
            digest.update(block)
            saved.write(block)
    if not compare_digest(digest.hexdigest(), expected):
        raise ValueError("snapshot differs from the approved SHA-256")


def publish(projector, source, output, month, approved, *, sha256_export=None):
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}", month):
        raise ValueError("expected a YYYY-MM month")
    date.fromisoformat(month + "-01")
    if not re.fullmatch(r"[0-9a-f]{64}", approved):
        raise ValueError("expected an approved lowercase SHA-256")
    source = source.absolute()
    if not source.is_file():
        raise ValueError("expected a regular Parquet input")
    if output.exists() and output.samefile(source):
        raise ValueError("report must not replace its input")

    with TemporaryDirectory(dir=output.parent, prefix=".tlc-monthly-") as folder:
        staging = Path(folder)
        snapshot = staging / "approved.parquet"
        if sha256_export is None:
            copy_and_check(source, snapshot, approved)
        else:
            subprocess.run([sha256_export, source, snapshot, approved], check=True, timeout=120)

        report = staging / "report.csv"
        subprocess.run([projector, snapshot, report], check=True, timeout=120)
        csv = report.read_bytes()
        receipt = dict(month=month, policy=POLICY, input_sha256=approved,
                       csv_sha256=sha256(csv).hexdigest(), csv=csv.decode("ascii"))
        complete = staging / "complete.json"
        with complete.open("x", encoding="ascii") as record:
            json.dump(receipt, record, separators=(",", ":"))
            record.write("\n")
            record.flush()
            os.fsync(record.fileno())
        os.replace(complete, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("projector", type=lambda value: Path(value).resolve())
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("month")
    parser.add_argument("approved")
    parser.add_argument("--sha256-export", type=lambda value: Path(value).resolve())
    try:
        publish(**vars(parser.parse_args()))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
