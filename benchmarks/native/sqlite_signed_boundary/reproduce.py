"""Compare published Mizume with a signed-value prototype on fixed input."""
import argparse
from fractions import Fraction
from hashlib import file_digest
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

import pyarrow.parquet as pq

SOURCES = {
    "sqlite3.c": "0c657666d819f261cc4007526ad57e1669de9949df7a8ea847aa284a2bf0ee52",
    "sqlite3.h": "d6c84557261893439b341d2e6c35187ae3ea24fbfd843ad94616f72d89242b8c",
}
MONTHS = {
    "2024-12": ("41ebf7db80bebde60c58e5143c14cdf38ad04a0f3e3ff44215b3e240d55f6c78", 10_388_978_646),
    "2025-01": ("9af277e4c0d3f9deb30644da822981e1e7df6af58313170fd3aa8a474485488a", 8_900_502_680),
}
HERE = Path(__file__).resolve().parent


def sha256(path):
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def prepare_ledger(root, parquet):
    values = {}
    for month, (approved, total) in MONTHS.items():
        path = parquet / f"{month}.parquet"
        if sha256(path) != approved:
            raise ValueError(f"source identity mismatch: {path}")
        readers = pq.ParquetFile(path).iter_batches(batch_size=4096, columns=["total_amount"])
        refund = next(value for batch in readers for value in batch.column(0).to_pylist()
                      if value is not None and value < 0)
        values[month + "_total"] = total
        values[month + "_refund"] = round(Fraction(refund) * 100)
    values.update(min=-(1 << 63), max=(1 << 63) - 1,
                  above_js=(1 << 53) + 1, below_js=-(1 << 53) - 1,
                  null=None, float=1.5, text="123", blob=b"7")
    path = root / "ledger.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE ledger(name TEXT PRIMARY KEY, cents)")
        db.executemany("INSERT INTO ledger VALUES(?, ?)", values.items())
    return path, values


def control_rows(values):
    storage_classes = {int: 1, float: 2, str: 3, bytes: 4, type(None): 5}
    lines = []
    for name, value in values.items():
        kind = storage_classes[type(value)]
        if kind == 1:
            truncated = (value + (1 << 31)) % (1 << 32) - (1 << 31)
            lines.append(f"{name}\t{kind}\t{value}\t{truncated}\n")
        else:
            lines.append(f"{name}\t{kind}\trejected\n")
    return "".join(lines)


def run(root, *args, capture=False):
    result = subprocess.run(
        args, cwd=root, text=True, check=True, stdout=subprocess.PIPE if capture else None,
    )
    return result.stdout


def replay(args):
    root = args.work
    root.mkdir()
    for filename, expected in SOURCES.items():
        path = args.sqlite / filename
        if sha256(path) != expected:
            raise ValueError(f"SQLite source identity mismatch: {path}")
        shutil.copyfile(path, root / filename)
    for filename in ("ledger.c", "control.c", "host.c"):
        shutil.copyfile(HERE / filename, root / filename)
    ledger, values = prepare_ledger(root, args.parquet)
    run(root, "clang", "-O2", "-fPIC", "-DSQLITE_OMIT_LOAD_EXTENSION", "-I.", "-c", "sqlite3.c")
    run(root, "clang", "-O2", "-fPIC", "-I.", "-Wall", "-Werror", "-c", "ledger.c")
    run(root, "clang", "-I.", "-Wall", "-Werror", "control.c", "sqlite3.o", "-lm", "-o", "control")
    independent = run(root, root / "control", ledger, capture=True)
    if independent != control_rows(values):
        raise ValueError("the independent SQLite reader disagrees with the input values")
    (root / "control.tsv").write_text(independent)
    archive = root / "ledger.a"
    run(root, "ar", "rcs", archive, "ledger.o", "sqlite3.o")
    pin = sha256(archive)
    (root / "archives").mkdir()
    shutil.copyfile(archive, root / "archives" / (pin + ".a"))
    (root / "ledger.pin").write_text(pin + "\n")
    results = {
        variant: json.loads(run(root, sys.executable, HERE / "build.py", compiler, root,
                                variant, capture=True))
        for variant, compiler in (("bytes", args.published), ("opaque", args.published),
                                  ("typed", args.experimental), ("mismatch", args.experimental))
    }
    common = results["bytes"]["observed"]
    assert common == results["opaque"]["observed"] == results["typed"]["observed"]
    results["bridge"] = json.loads(run(root, sys.executable, HERE / "bridge.py",
                                       args.experimental, root, capture=True))
    results["inputs"] = {
        "parquet_sha256": {month: value[0] for month, value in MONTHS.items()},
        "sqlite_source_sha256": SOURCES, "ledger_sha256": sha256(ledger), "archive_sha256": pin,
    }
    results["compiler_sha256"] = {
        "published": sha256(args.published), "experimental": sha256(args.experimental),
    }
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("published", "experimental", "sqlite", "parquet", "work"):
        parser.add_argument(name, type=lambda path: Path(path).resolve())
    args = parser.parse_args()
    print(json.dumps(replay(args), indent=2))


if __name__ == "__main__":
    main()
