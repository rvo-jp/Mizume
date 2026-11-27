"""Replay published Parquet column-order changes in native C++ and Rust readers."""

from argparse import ArgumentParser
from functools import partial
from hashlib import sha256
import json
from math import isnan
from pathlib import Path
from shutil import copyfile
from struct import pack, unpack
from subprocess import run
from tempfile import TemporaryDirectory


SOURCE = Path(__file__).with_name("parquet_order")
CPP_VERSIONS = ("24.0.0", "26.0.1")
FIXTURES = {
    "int96_timestamp_order.parquet": "e35f8748d286a729e719a01c5411f81c79802d61a55046d5cf9a663918a14644",
    "nan_in_stats.parquet": "77d921ab7bed54232da778f920f423bd821075353b6147e3680f5b20c85f6337",
}
EARLY = (2440000, 123)
SAME_DAY = (2440588, 1000)
LATE = (2440588, 86_399_999_999_999)
NEXT_DAY = (2440589, 0)
TIMESTAMPS = (LATE, NEXT_DAY, EARLY, SAME_DAY)


def command(args, cwd):
    proc = run(args, cwd=cwd, capture_output=True, timeout=300)
    if proc.returncode:
        raise RuntimeError(f"{args[0]} exited {proc.returncode}: {proc.stderr[-3500:].decode(errors='replace')}")
    return proc.stdout.decode()


def build_cpp_reader(work, wheels, version):
    directory = wheels / f"cpp-{version}" / "pyarrow"
    parquet, arrow = (next(directory.glob(f"lib{library}.*.dylib")) for library in ("parquet", "arrow"))
    binary = work / f"cpp-{version}"
    command(["clang++", "-std=c++20", "-O2", "-I", directory / "include", SOURCE / "reader.cpp",
             parquet, arrow, "-Wl,-rpath," + str(directory), "-o", binary], work)
    return binary


def build_readers(work, wheels, *, offline):
    readers = {f"cpp-{version}": build_cpp_reader(work, wheels, version) for version in CPP_VERSIONS}
    project = work / "rust-reader"
    project.mkdir()
    for name in ("Cargo.toml", "Cargo.lock", "reader.rs"):
        copyfile(SOURCE / name, project / name)
    target = work / "cargo-target"
    for version, feature in (("59.0.0", "legacy"), ("60.2.0", "modern")):
        args = ["--offline"] if offline else []
        command(["cargo", "build", "--release", "--locked", "--target-dir", target,
                 "--no-default-features", "--features", feature, *args], project)
        binary = work / f"rust-{version}"
        (target / "release/parquet-order-replay").rename(binary)
        readers[binary.name] = binary
    return readers


def prepare_fixtures(inputs, work):
    paths = {name: inputs / name for name in FIXTURES}
    for name, path in paths.items():
        if sha256(path.read_bytes()).hexdigest() != FIXTURES[name]:
            raise ValueError(f"unexpected upstream fixture: {name}")
    timestamp, nan = paths.values()
    original = timestamp.read_bytes()
    legacy = bytearray(original)
    # The pinned footer's ColumnOrder changes from union field 3 to field 1.
    assert original[-12:-8] == b"\x3c\x00\x00\x00"
    legacy[-12] = 0x1C
    # Use a plausible late lower bound in the page index and the row-group footer.
    # Leave the identical bytes in the data page intact.
    for offset in (104, 241):
        end = offset + 12
        assert original[offset:end] == pack("<qi", EARLY[1], EARLY[0])
        legacy[offset:end] = pack("<qi", SAME_DAY[1], SAME_DAY[0])
    derived = work / "legacy-order.parquet"
    derived.write_bytes(legacy)
    return {"int96": timestamp, "legacy_int96": derived, "legacy_nan": nan}


def observe(binary, fixture):
    pages, group, order, version = [], None, None, None
    for line in command([binary, "metadata", fixture], fixture.parent).splitlines():
        tag, *values = line.split()
        if tag == "order" and order is None:
            order, = values
        elif tag == "version" and version is None:
            version, = values
        elif tag == "page":
            lower, upper = map(bytes.fromhex, values)
            pages.append((lower, upper))
        elif tag == "group" and group is None:
            lower, upper = map(bytes.fromhex, values)
            group = (lower, upper)
        else:
            raise ValueError(f"unexpected observation from {binary.name}: {line}")
    if order is None:
        raise ValueError(f"missing column order from {binary.name}")
    if binary.name.startswith("cpp-") and binary.name != f"cpp-{version}":
        raise ValueError(f"{binary.name} loaded Arrow {version}")
    return dict(order=order, group=group, pages=pages)


def read_rows(binary, fixture):
    rows = []
    for line in command([binary, "rows", fixture], fixture.parent).splitlines():
        tag, value = line.split()
        if tag != "row":
            raise ValueError(f"unexpected row from {binary.name}: {line}")
        rows.append(bytes.fromhex(value))
    return rows


def chronological(raw):
    nanos, day = unpack("<qi", raw)
    return day, nanos


def decimal(raw):
    value, = unpack("<d", raw)
    return value


def assess(queries, reference, scan, count, allow_scan):
    scans, lost_results = 0, 0
    for query in queries:
        if allow_scan(query):
            scans += 1
            observed = scan()
            if observed != reference:
                raise ValueError("the full scan changed while replaying a pruning decision")
        else:
            lost_results += count(reference, query)
    return dict(scans=scans, lost_results=lost_results)


def evaluate_timestamp(report, read, *, legacy):
    def scan():
        return list(map(chronological, read()))

    rows = scan()
    assert rows == list(TIMESTAMPS), rows
    expected_bounds = (SAME_DAY if legacy else EARLY, NEXT_DAY)
    group, pages = report["group"], report["pages"]
    observations = ([group] if group else []) + pages
    assert observations and all(tuple(map(chronological, values)) == expected_bounds
                                for values in observations), report
    queries = (*TIMESTAMPS, (EARLY[0] - 1, 0), (NEXT_DAY[0] + 1, 0))
    lower, upper = expected_bounds
    known_order = report["order"] == "INT96_TIMESTAMP_ORDER"
    if legacy:
        assert not known_order, report
    raw_lower, raw_upper = observations[0]

    def raw_scan(query):
        encoded = pack("<qi", query[1], query[0])
        return raw_lower <= encoded <= raw_upper

    return dict(
        order=report["order"], group_bounds=group is not None, page_bounds=len(pages),
        full_scan_results=[rows.count(query) for query in queries],
        order_aware=assess(queries, rows, scan, list.count, lambda q: not known_order or lower <= q <= upper),
        trust_bounds_without_order=assess(queries, rows, scan, list.count, lambda q: lower <= q <= upper),
        compare_encoded_bytes=assess(queries, rows, scan, list.count, raw_scan),
    )


def evaluate_nan(report, read):
    raw = read()
    rows = list(map(decimal, raw))
    assert len(rows) == 2 and rows[0] == 1.0 and isnan(rows[1]), rows
    assert report["group"] is not None and not report["pages"], report
    lower, upper = map(decimal, report["group"])
    assert lower == 1.0 and isnan(upper), report
    queries = (1.0, 0.5, 2.0, "is_nan")

    def count(encoded, query):
        rows = map(decimal, encoded)
        return sum(isnan(row) if query == "is_nan" else row == query for row in rows)

    def side_aware(query):
        return query == "is_nan" or (isnan(lower) or lower <= query) and (isnan(upper) or query <= upper)

    return dict(
        order=report["order"], group_bounds=["1.0", "NaN"],
        full_scan_results=[count(raw, query) for query in queries],
        side_aware=assess(queries, raw, read, count, side_aware),
        trust_both_bounds=assess(queries, raw, read, count, lambda q: q == "is_nan" or lower <= q <= upper),
    )


def measure(readers, fixtures):
    results = {}
    for name, binary in readers.items():
        def trial(case):
            path = fixtures[case]
            return observe(binary, path), partial(read_rows, binary, path)

        timestamp = evaluate_timestamp(*trial("int96"), legacy=False)
        legacy = evaluate_timestamp(*trial("legacy_int96"), legacy=True)
        nan = evaluate_nan(*trial("legacy_nan"))
        assert all(test[mode]["lost_results"] == 0
                   for test, mode in ((timestamp, "order_aware"), (legacy, "order_aware"), (nan, "side_aware")))
        assert legacy["trust_bounds_without_order"]["lost_results"] == 1, legacy
        assert timestamp["compare_encoded_bytes"]["lost_results"] == 4, timestamp
        assert nan["trust_both_bounds"]["lost_results"] == 1, nan
        results[name] = dict(int96=timestamp, legacy_int96=legacy, legacy_nan=nan)
    return results


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("fixtures", type=Path, help="directory containing the two upstream Parquet files")
    parser.add_argument("wheels", type=Path, help="directory containing cpp-VERSION/pyarrow wheel contents")
    parser.add_argument("--offline", action="store_true", help="use already cached Rust dependencies")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-parquet-order-") as tmp:
        work = Path(tmp)
        fixtures = prepare_fixtures(args.fixtures.resolve(), work)
        readers = build_readers(work, args.wheels.resolve(), offline=args.offline)
        results = measure(readers, fixtures)
    print(json.dumps(results, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
