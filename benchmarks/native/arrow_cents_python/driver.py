"""Run the native totals on a Parquet file and emit CSV after reaching EOF."""
import argparse
from pathlib import Path
import sys

import pyarrow as arrow
import pyarrow.parquet as parquet

from _mizume_arrow_cents import aggregate
from benchmarks.native.parquet_cents.construction import MAX_BATCH
from benchmarks.native.parquet_cents.report import csv_report


def compute(source):
    with parquet.ParquetFile(source, page_checksum_verification=True) as file:
        required = {"PULocationID": arrow.int32(), "total_amount": arrow.float64()}
        for name, field_type in required.items():
            index = file.schema_arrow.get_field_index(name)
            if index < 0 or file.schema_arrow.field(index).type != field_type:
                raise ValueError(f"expected one {name} column of type {field_type}")
        expected = file.metadata.num_rows
        observed = 0

        def batches():
            nonlocal observed
            for batch in file.iter_batches(batch_size=min(MAX_BATCH, 65536),
                                           columns=list(required)):
                observed += batch.num_rows
                yield batch.column("PULocationID"), batch.column("total_amount")
            if observed != expected:
                raise ValueError("incomplete Parquet input")

        return csv_report(aggregate(batches()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", nargs="?", type=Path,
                        help="new output inside an enclosing publication transaction")
    args = parser.parse_args()
    try:
        csv = compute(args.input)
        if args.output is None:
            sys.stdout.buffer.write(csv)
        else:
            with args.output.open("xb") as target:
                target.write(csv)
    except (OSError, TypeError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
