"""Replay a two-month handoff and compare committed reports independently."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import shlex
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter_ns

import duckdb
import pyarrow.parquet as parquet

from benchmarks.native.parquet_cents.monthly import publish
from benchmarks.native.parquet_cents.verify import expected, fixture, sha

MONTHS = {
    "2024-12": "41ebf7db80bebde60c58e5143c14cdf38ad04a0f3e3ff44215b3e240d55f6c78",
    "2025-01": "9af277e4c0d3f9deb30644da822981e1e7df6af58313170fd3aa8a474485488a",
}


def check_receipt(body, month, digest, csv):
    assert json.loads(body) == {
        "month": month, "policy": "tlc-yellow-zone-cents-v1", "input_sha256": digest,
        "csv_sha256": sha256(csv).hexdigest(), "csv": csv.decode("ascii"),
    }


def refuse(projector, source, target, approved, export, *, error_prefix=None, command=None):
    before = target.read_bytes()
    try:
        publish(projector, source, target, "2025-01", approved, sha256_export=export)
    except ValueError as error:
        assert command is None and error_prefix is not None and str(error).startswith(error_prefix), error
    except subprocess.CalledProcessError as error:
        assert command is not None and error.cmd[0] == command and error.returncode == 65, error
    else:
        raise AssertionError("unexpected publication")
    assert target.read_bytes() == before
    assert not list(target.parent.glob(".tlc-monthly-*"))


def check_failures(projector, export, work, target, oracle):
    early = fixture(work / "same-rows-a.parquet", [(1, 0.125)] * 8)
    other = fixture(work / "same-rows-b.parquet", [(1, 0.375)] * 8)
    invalid = fixture(work / "bad-zone.parquet", [(1, 1.0)] * 8 + [(266, 1.0)])
    csv = expected(oracle, early)[0]
    assert parquet.read_metadata(early).num_rows == parquet.read_metadata(other).num_rows == 8
    approved, different = sha(early), sha(other)
    # An uncallable projector distinguishes hash rejection from late-stage rejection.
    refuse(work / "unavailable-projector", other, target, approved, export,
           error_prefix="snapshot differs", command=export)
    refuse(projector, invalid, target, sha(invalid), export, command=projector)
    refuse(projector, early, early, approved, export, error_prefix="report must not replace")
    assert sha(early) == approved

    wrapper = work / "change-source"
    wrapper.write_text(
        "#!/bin/sh\nset -e\n"
        f"mv -f {shlex.quote(str(other))} {shlex.quote(str(early))}\n"
        f'exec {shlex.quote(str(projector))} "$@"\n',
    )
    wrapper.chmod(0o755)
    publish(wrapper, early, target, "2025-01", approved, sha256_export=export)
    check_receipt(target.read_bytes(), "2025-01", approved, csv)
    assert sha(early) == different
    assert not list(work.glob(".tlc-monthly-*"))
    return dict(same_rows_wrong_input_rejected_before_decode=True, invalid_last_row_keeps_previous=True,
                direct_output_alias_rejected=True, path_replaced_after_approval_uses_snapshot=True)


def replay(data, mizume_client, cpp_client, sha256_export, rounds):
    modes = {
        "mizume": (mizume_client, sha256_export),
        "cpp": (cpp_client, None),
    }
    reports = {}
    with TemporaryDirectory(prefix="tlc-monthly-run-") as directory, duckdb.connect(
        config={"threads": 1},
    ) as oracle:
        work = Path(directory)
        targets = {name: work / f"{name}.json" for name in modes}
        previous = {}
        for month, approved in MONTHS.items():
            source = data / f"{month}.parquet"
            assert sha(source) == approved
            csv, rows, negative, zones, cents = expected(oracle, source)
            schema = parquet.ParquetFile(source).schema_arrow
            assert str(schema.field("PULocationID").type) == "int32"
            assert str(schema.field("total_amount").type) == "double"
            congestion = "cbd_congestion_fee" in schema.names
            assert congestion == (month == "2025-01")
            times = {name: [] for name in modes}
            for trial in range(rounds + 1):
                order = list(modes) if trial % 2 == 0 else list(reversed(modes))
                for name in order:
                    projector, export = modes[name]
                    target = targets[name]
                    old = target.open("rb") if trial == 0 and target.exists() else None
                    try:
                        start = perf_counter_ns()
                        publish(projector, source, target, month, approved, sha256_export=export)
                        elapsed = (perf_counter_ns() - start) / 1_000_000
                        check_receipt(target.read_bytes(), month, approved, csv)
                        if old:
                            assert old.read() == previous[name]
                    finally:
                        if old:
                            old.close()
                    if trial:
                        times[name].append(elapsed)
                assert targets["mizume"].read_bytes() == targets["cpp"].read_bytes()
            previous = {name: target.read_bytes() for name, target in targets.items()}
            reports[month] = dict(
                input_sha256=approved, rows=rows, negative_rows=negative, zones=zones, grand_total_cents=cents,
                has_congestion_fee=congestion, csv_sha256=sha256(csv).hexdigest(),
                annotated_sha256=sha(targets["mizume"]), milliseconds=times,
                median_milliseconds={name: median(v) for name, v in times.items()},
            )

        checks = {}
        for name, (projector, export) in modes.items():
            folder = work / name
            folder.mkdir()
            checks[name] = check_failures(projector, export, folder, targets[name], oracle)
    return dict(reports=reports, open_old_reader_observes_old_revision=True, boundary_checks=checks,
                artifacts={item.name: sha(item) for item in (mizume_client, cpp_client, sha256_export)})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("data", "mizume_client", "cpp_client", "sha256_export"):
        parser.add_argument(name, type=lambda value: Path(value).resolve())
    parser.add_argument("--rounds", type=int, default=7)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("expected a positive number of rounds")
    print(json.dumps(replay(**vars(args)), indent=2))
