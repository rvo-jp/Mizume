"""Check an extended calendar feed against Python CSV and the real DuckDB import."""

import argparse
import csv
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory

from .__main__ import ADAPTER

COLUMNS = ("service_id", "date", "exception_type")


def import_calendar(node, importer, directory):
    result = run([node, ADAPTER, importer], cwd=directory, capture_output=True, timeout=30, check=True)
    return json.loads(result.stdout)


def compare(args, directory):
    data = args.feed.read_bytes()
    original = csv.DictReader(StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    header = original.fieldnames
    if set(header or ()) <= set(COLUMNS):
        raise ValueError("expected a source with extension columns")
    expected = [[row[key] for key in COLUMNS] for row in original]
    source = directory / "input.csv"
    source.write_bytes(data)
    direct = import_calendar(args.node, args.importer, directory)
    if direct["accepted"] or direct["tables_after_rollback"] != 0:
        raise ValueError(f"the independent importer did not reject the original: {direct!r}")
    strict = run([args.app, source], cwd=directory, capture_output=True, timeout=12)
    if (strict.returncode, strict.stdout, strict.stderr) != (
        65, b"", b'{"error":"invalid_columns","record":1}\n'
    ):
        raise ValueError(f"strict mode did not reject extension columns: {strict!r}")

    selected = run([args.app, "--emit", "standard", source], cwd=directory,
                   capture_output=True, timeout=12, check=True)
    output = selected.stdout
    rows = iter(csv.reader(StringIO(output.decode("utf-8"), newline=""), strict=True))
    if selected.stderr or tuple(next(rows, ())) != COLUMNS or list(rows) != expected:
        raise ValueError("the projected feed changed a selected value or its column")
    if source.read_bytes() != data:
        raise ValueError("the projection modified the source file")

    projected = directory / "projected"
    projected.mkdir()
    (projected / "input.csv").write_bytes(output)
    imported = import_calendar(args.node, args.importer, projected)
    if not imported["accepted"] or imported["count"] != len(expected):
        raise ValueError(f"the independent importer rejected the projection: {imported!r}")
    return dict(source_sha256=sha256(data).hexdigest(), source_columns=header,
                projected_sha256=sha256(output).hexdigest(), projected_columns=list(COLUMNS),
                projected_records=len(expected), project_preserved_values=True,
                original_import=direct, strict_status=strict.returncode, projected_import=imported)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("app", "importer", "node", "feed"):
        parser.add_argument("--" + option, type=lambda path: Path(path).resolve(strict=True),
                            required=True)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-calendar-projection-") as temporary:
        print(json.dumps(compare(args, Path(temporary)), indent=2))


if __name__ == "__main__":
    main()
