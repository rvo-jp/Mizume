"""Verify Arrow windows against an independently decoded Parquet column."""

from argparse import ArgumentParser
from hashlib import file_digest, sha256
import json
from pathlib import Path
from statistics import median
from subprocess import run

import duckdb

from benchmarks.native.arrow_borrowed_window.construction import digest

PARQUET_SHA256 = "9af277e4c0d3f9deb30644da822981e1e7df6af58313170fd3aa8a474485488a"


def synthetic(rows):
    state = 0x751327d
    result = []
    for index in range(rows + 11):
        state = (state * 1664525 + 1013904223) & 0xFFFFFFFF
        if index >= 11:
            result.append(None if (state >> 28) % 3 == 0 else state)
    return result


def verify(client, parquet):
    with parquet.open("rb") as source:
        assert file_digest(source, "sha256").hexdigest() == PARQUET_SHA256
    with duckdb.connect(config={"threads": 1, "preserve_insertion_order": True}) as decoder:
        parquet_values = [value for (value,) in decoder.execute(
            "select PULocationID from read_parquet(?) limit 65536", [str(parquet)]
        ).fetchall()]
    assert len(parquet_values) == 65536
    completed = run([client, parquet], env={"PATH": ""}, check=True, capture_output=True,
                    text=True, timeout=60)
    rows = list(map(json.loads, completed.stdout.splitlines()))
    actual = {(entry["profile"], entry["rows"]): entry for entry in rows}
    expected = {(profile, rows) for profile in ("nyc_tlc", "offset_and_nulls")
                for rows in (4096, 65536)}
    assert len(rows) == len(expected) and set(actual) == expected
    for (profile, rows), entry in actual.items():
        values = parquet_values[:rows] if profile == "nyc_tlc" else synthetic(rows)
        assert (entry["nulls"], entry["digest"]) == (
            values.count(None), digest(values) & 0xFFFFFFFF
        )
        assert entry["bit_origin"] == (0 if profile == "nyc_tlc" else 3)
        arms = entry["ns_per_row"]
        assert set(arms) == {"mizume", "direct_c", "per_cell_mizume", "per_cell_c"}
        assert all(len(samples) == 24 and min(samples) > 0 for samples in arms.values())
        entry["median_ns_per_row"] = {arm: median(samples) for arm, samples in arms.items()}
    return dict(parquet_sha256=PARQUET_SHA256, client_sha256=sha256(client.read_bytes()).hexdigest(),
                independent_decoder="DuckDB " + duckdb.__version__, profiles=list(actual.values()))


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("client", type=Path)
    p.add_argument("parquet", type=Path)
    args = p.parse_args()
    print(json.dumps(verify(args.client.resolve(), args.parquet.resolve()), indent=2))
