"""Run the full projected Parquet report against independent SQL and failure cases."""

from argparse import ArgumentParser
from ctypes import CDLL, POINTER, c_int32, c_size_t, c_uint8
from hashlib import file_digest, sha256
from itertools import permutations
import json
import os
from pathlib import Path
import resource
import signal
import sys
from statistics import median
from subprocess import Popen, run
from tempfile import TemporaryDirectory
from time import perf_counter, sleep

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from benchmarks.native.arrow_borrowed_window.verify import PARQUET_SHA256
from benchmarks.native.parquet_zone_count.construction import (
    COUNTER_BYTES, INVALID_SHAPE, MAX_COUNT, OVERFLOW, counts,
)

COLUMN = "PULocationID"
SENTINEL = b"the previous report must stay at this path\n"
HEADER = b"location_id,trips\n"


def sha(path):
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def expected_report(decoder, path):
    rows = decoder.execute(
        "select PULocationID, count(*) from read_parquet(?) "
        "group by 1 order by PULocationID is null, PULocationID", [str(path)]
    ).fetchall()
    assert all(zone is None or 1 <= zone <= 265 for zone, _ in rows)
    expected = HEADER + b"".join(f"{'NULL' if zone is None else zone},{count}\n".encode()
                                  for zone, count in rows)
    return expected, sum(count for _, count in rows), len(rows)


def invoke(client, source, target, *, batch=None, **options):
    flags = []
    if batch is not None:
        flags += ["--batch-size", str(batch)]
    return run([*client, *flags, source, target], env={"PATH": ""}, capture_output=True, timeout=30, **options)


def fail(client, source, target, code, diagnostic, **options):
    target.write_bytes(SENTINEL)
    previous = target.stat()
    reply = invoke(client, source, target, **options)
    assert reply.returncode == code, (reply.returncode, reply.stderr)
    assert not reply.stdout and diagnostic in reply.stderr, reply.stderr
    assert target.read_bytes() == SENTINEL
    assert target.stat().st_ino == previous.st_ino
    assert not list(target.parent.glob(".mizume-zones-*"))
    return reply.stderr.decode().strip()


def array(values):
    return pa.array(values, type=pa.int32())


def write_fixture(path, *arrays, names=None, rows=4):
    table = pa.Table.from_arrays(arrays, names=names or [COLUMN])
    pq.write_table(table, path, row_group_size=rows, write_page_checksum=True,
                   use_dictionary=False, compression=None)
    return path


def corrupt_page(path, column, row_group):
    piece = pq.ParquetFile(path).metadata.row_group(row_group).column(column)
    assert piece.dictionary_page_offset is None
    assert piece.total_compressed_size > 8
    with path.open("r+b") as target:
        position = piece.data_page_offset + piece.total_compressed_size - 1
        target.seek(position)
        last = target.read(1)
        assert last
        target.seek(position)
        target.write(bytes([last[0] ^ 0x01]))


def limit_output():
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (16, 16))


def check_foreign_state(library):
    count = CDLL(str(library)).parquet_count_zone_batch
    span = POINTER(c_uint8)
    count.argtypes = (span, c_size_t, span, c_size_t, c_size_t, c_size_t, span, c_size_t, span, c_size_t)
    count.restype = c_int32

    def raw(data):
        return (c_uint8 * len(data)).from_buffer_copy(data)

    def check(values, bitmap, rows, origin, previous, status, expected=None, width=COUNTER_BYTES):
        dest = bytes([91]) * width
        values_ptr, bitmap_ptr, source, destination = map(raw, (values, bitmap, previous, dest))
        reply = count(values_ptr, len(values), bitmap_ptr, len(bitmap), rows, origin,
                      source, len(previous), destination, width)
        assert reply == status
        assert bytes(source) == previous
        assert bytes(destination) == (dest if expected is None else expected)

    first, second, old = bytes([1,0,0,0]), bytes([2,0,0,0]), counts(z2=MAX_COUNT)
    check(first + second, b"", 2, 0, old, OVERFLOW)
    check(first * 2 + bytes([0,0,0,0]), b"", 3, 0, counts(z2=45), 3)
    check(b"", b"", 0, 0, counts(z1=5), INVALID_SHAPE, width=COUNTER_BYTES-1)
    check(b"", b"", 0, 0, counts(z1=MAX_COUNT), 0, counts(z1=MAX_COUNT))
    # A high prior count must survive both 32-bit halves and a regular increment.
    check(second, b"", 1, 0, counts(z2=(1<<32)-1), 0, counts(z2=1<<32))
    return 5


def fault_cases(client, real, work, decoder, expected):
    target = work / "report.csv"
    empty = write_fixture(work / "empty.parquet", array([]))
    cases = {}
    for label, source, expected_csv in (
        ("empty", empty, HEADER),
        ("tiny_batches_and_nulls", write_fixture(work/"small.parquet",array([2,None,264,2,265,None,1,2,1])),
         b"location_id,trips\n1,2\n2,3\n264,1\n265,1\nNULL,2\n"),
    ):
        reply = invoke(client, source, target, batch=1)
        assert reply.returncode == 0 and not reply.stdout and not reply.stderr, reply
        assert target.read_bytes() == expected_csv == expected_report(decoder, source)[0]
        cases[label] = True

    # An unrelated nested field changes the physical numbering; the named top-level
    # leaf still must be selected. Its second row group's unselected data is damaged.
    pair = pa.StructArray.from_arrays([array([9] * 8), array([1] * 8)], names=["a", "b"])
    mixed = write_fixture(work/"projected.parquet", pair, array([1,2,None,2,4,2,4,None]),
                          names=["unselected", COLUMN])
    mixed_expected = expected_report(decoder, mixed)[0]
    corrupt_page(mixed, column=0, row_group=1)
    reply = invoke(client, mixed, target, batch=4)
    assert reply.returncode == 0 and target.read_bytes() == mixed_expected, reply
    cases["projected_nested_columns_and_unselected_damage"] = True

    bad_zone = write_fixture(work/"domain.parquet",array([1,2,1,2,265,None,264,2,1,266]))
    cases["late_domain_rejection"] = fail(client, bad_zone, target, 65, b"row 10", batch=4)
    reply = invoke(client, bad_zone, work/"never-created.csv", batch=4)
    assert reply.returncode == 65 and not (work/"never-created.csv").exists()
    cases["invalid_input_leaves_absent_output"] = True

    checksum = write_fixture(work/"checksum.parquet",array([1,2,1,2,265,None,264,2,1,2]))
    corrupt_page(checksum, column=0, row_group=2)
    cases["late_selected_checksum_failure"] = fail(client, checksum, target, 65, b"after 8 rows", batch=4)
    assert "CRC" in cases["late_selected_checksum_failure"]

    wrong = write_fixture(work/"wide.parquet", pa.array([1,2],type=pa.int64()))
    cases["wrong_type"] = fail(client, wrong, target, 65, b"top-level int32")
    duplicate = write_fixture(work/"duplicate.parquet",array([1,2]),array([5,6]),names=[COLUMN,COLUMN])
    cases["duplicate_column"] = fail(client, duplicate, target, 65, b"one top-level")
    no_column = write_fixture(work/"missing.parquet", array([1,2]), names=["other"])
    cases["missing_column"] = fail(client, no_column, target, 65, b"expected a PULocationID")
    truncated = work/"not-parquet"
    truncated.write_bytes(b"")
    cases["zero_byte_file_invalid"] = fail(client, truncated, target, 65, b"Invalid")
    pipe = work/"pipe"
    os.mkfifo(pipe)
    cases["nonregular_input"] = fail(client, pipe, target, 65, b"regular file")

    alias = work/"source-link.parquet"
    other = write_fixture(work/"alias-source.parquet",array([1,2]))
    os.link(other, alias)
    original = sha(other)
    reply = invoke(client, other, alias)
    assert reply.returncode == 74 and b"same file" in reply.stderr and sha(other) == sha(alias) == original
    cases["refuse_source_alias"] = True
    linked = work/"destination-link"
    linked.symlink_to(target)
    reply = invoke(client, real, linked)
    assert reply.returncode == 74 and linked.is_symlink() and target.read_bytes() == SENTINEL
    cases["refuse_destination_symlink"] = True
    directory = work/"directory-output"
    directory.mkdir()
    reply = invoke(client, real, directory)
    assert reply.returncode == 74 and directory.is_dir()
    cases["refuse_destination_directory"] = True
    cases["staging_write_fails"] = fail(client,real,target,74,b"write report",preexec_fn=limit_output)

    # Observe the real file across a successful process. Every view is complete.
    with Popen([*client,real,target],env={"PATH":""},stdout=-1,stderr=-1) as running:
        observed = 0
        deadline = perf_counter() + 15
        while running.poll() is None:
            if perf_counter() >= deadline:
                running.kill()
                raise TimeoutError("real-file atomic replacement did not finish")
            assert target.read_bytes() in (SENTINEL, expected)
            observed += 1
            sleep(0.001)
        assert running.communicate() == (b"", b"") and running.returncode == 0
    assert observed > 0 and target.read_bytes() == expected
    assert not list(work.glob(".mizume-zones-*"))
    cases["complete_file_replacement"] = observed
    return cases


def measure(arms, source, work, expected, rounds):
    report = work / "timed.csv"
    results = {mode: [] for mode in arms}
    order = tuple(permutations(arms))
    for trial in range(rounds):
        for mode in order[trial % len(order)]:
            start = perf_counter()
            reply = invoke(arms[mode], source, report)
            results[mode].append((perf_counter() - start) * 1000)
            assert reply.returncode == 0 and not reply.stdout and not reply.stderr, reply
            assert report.read_bytes() == expected
    return dict(elapsed_ms=results, median_ms={mode: median(samples) for mode,samples in results.items()})


def check_loaded(client, library, parquet, output, expected):
    wheel = Path(pa.get_library_dirs()[0]).resolve()
    if sys.platform == "darwin":
        key, mode, marker = "DYLD_PRINT_LIBRARIES", "1", "> "
        foreign = [wheel / f"lib{name}.2400.dylib" for name in ("arrow", "parquet")]
    else:
        key, mode, marker = "LD_DEBUG", "libs", "calling init: "
        foreign = [wheel / f"lib{name}.so.2400" for name in ("arrow", "parquet")]
    completed = run([*client, parquet, output], env={"PATH": "", key: mode},
                    capture_output=True, text=True, check=True, timeout=30)
    assert not completed.stdout and output.read_bytes() == expected
    loaded = {Path(path).resolve() for line in completed.stderr.splitlines()
              if (path := line.partition(marker)[2].strip()).startswith("/")}
    for dependency in (library, *foreign):
        assert dependency in loaded, (dependency.name, completed.stderr)
    return {dependency.name: sha(dependency) for dependency in (library, *foreign)}


def verify(client, library, parquet, rounds, graph_scope=False):
    assert sha(parquet) == PARQUET_SHA256
    with TemporaryDirectory(prefix="mz-zone-") as temporary, duckdb.connect(config={"threads": 1}) as decoder:
        work = Path(temporary)
        expected, rows, groups = expected_report(decoder, parquet)
        assert rows == 3475226 and groups == 261
        arms = {"mizume":(client,), "reference":(client,"--reference")}
        if graph_scope:
            arms["graph_scope"] = (client,"--graph-stream")
        subject = arms["graph_scope" if graph_scope else "mizume"]
        links = check_loaded(subject, library, parquet, work / "linked.csv", expected)
        faults = fault_cases(subject, parquet, work, decoder, expected)
        metrics = measure(arms, parquet, work, expected, rounds)
    return dict(input_sha256=PARQUET_SHA256,input_bytes=parquet.stat().st_size,rows=rows,zones=groups,
                row_groups=pq.ParquetFile(parquet).metadata.num_row_groups,
                report_sha256=sha256(expected).hexdigest(),report_bytes=len(expected),
                client_sha256=sha(client),linked_libraries=links,duckdb=duckdb.__version__,
                runtime_boundary_cases=check_foreign_state(library),cases=faults,**metrics)


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("client", type=Path)
    p.add_argument("library", type=Path)
    p.add_argument("parquet", type=Path)
    p.add_argument("--rounds", type=int, default=11)
    p.add_argument("--graph-scope", action="store_true")
    args = p.parse_args()
    if args.rounds < 1:
        p.error("--rounds must be positive")
    print(json.dumps(verify(args.client.resolve(),args.library.resolve(),args.parquet.resolve(),args.rounds,args.graph_scope),
                     ensure_ascii=False, indent=2))
