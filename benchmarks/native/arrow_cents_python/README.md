# Consume owner-managed Arrow arrays from Python
<!-- authority: agent -->

This Research B prototype issues the verified Mizume cents aggregator as a static archive and links it into a CPython extension. The Python application passes pairs of Arrow arrays, and the extension owns and releases each capsule's exported data during a synchronous call. Existing PyArrow consumers can keep their own Parquet decoding and batching policy.

## Build and run

Use the public Mizume v0.11.0 compiler, Clang, CPython 3.11 or later with its development headers, and PyArrow 24.0.0 for the Arrow C header and Parquet driver. The extension links no Arrow library. Run these commands from the repository root and use a new absolute build directory.

```sh
python3 -m benchmarks.native.arrow_cents_python.build "$mizume_binary" "$build" \
  "$(python3 -c 'import pyarrow; print(pyarrow.get_include())')"
PYTHONPATH="$build${PYTHONPATH:+:$PYTHONPATH}" \
  python3 -m benchmarks.native.arrow_cents_python.driver "$parquet_file"
```

The driver writes its CSV to standard output after completing the read and verification. Its optional output argument creates a new file inside a caller-managed publication transaction. The driver requires exactly one column named `PULocationID` of type `int32` and one named `total_amount` of type `float64`. It reads those columns with page checksum verification enabled.

## Boundary

`_mizume_arrow_cents.aggregate(pairs)` consumes an iterable of pairs of objects supporting the [Arrow PyCapsule protocol](https://arrow.apache.org/docs/format/CDataInterface/PyCapsuleInterface.html). It accepts CPU arrays of Arrow primitive `int32` and `float64`, in that order, with equal lengths, little-endian values, and independently sliced validity buffers. It returns the encoded aggregate state after clean exhaustion. [The CSV decoder](../parquet_cents/report.py) interprets that state. Nulls, range checks, rounding, and accumulation use the Mizume aggregate contract.

The producer must provide valid and sufficiently large buffers through completion of their release callbacks. The extension checks the declared shapes and arithmetic and borrows the buffers directly. Both capsule owners are released on every acquired path. An export error, invalid batch, interruption, or iterator failure raises without yielding a partial state.

## Verify

With DuckDB 1.4.3, PyArrow 24.0.0, and the NYC TLC Yellow Taxi December 2024 and January 2025 Parquet files in a single directory named by `$inputs`:

```sh
PYTHONPATH="$build${PYTHONPATH:+:$PYTHONPATH}" \
  python3 -m benchmarks.native.arrow_cents_python.verify "$inputs"
```

The verifier compares the reports with independent DuckDB and Python integer arithmetic, exercises the ownership and error paths, and confirms that failure in a later batch preserves a previously published report.

## Install a wheel in an existing application

The wheel supports regular CPython 3.11+ on the tested arm64 platforms. The
consumer installs it with pip and supplies its Arrow producer. The wheel has
no Python runtime dependencies and includes the already linked extension.

Run the build from this source checkout in an environment with
`setuptools==80.9.0`, pip, and the same compiler and headers as above.
A fixed source timestamp removes wheel ZIP timestamp variation.

```sh
export SOURCE_DATE_EPOCH="$(git log -1 --format=%ct)"
python3 -m benchmarks.native.arrow_cents_python.build_wheel \
  "$mizume_binary" "$wheel_dir" "$arrow_include"
```

On macOS the tag is `macosx_26_0_arm64`. On arm64 Linux the build emits
a local `linux_aarch64` wheel. On Debian 12 with `auditwheel==6.8.1` and
`patchelf==0.17.2.4`, check the dependencies and prepare the tagged wheel.

```sh
auditwheel show "$wheel_dir"/*.whl
auditwheel repair --plat manylinux_2_34_aarch64 --only-plat \
  -w "$checked_wheel_dir" "$wheel_dir"/*.whl
```

In the consumer environment, pass the resulting wheel path to
`python3 -m pip install --no-index "$wheel"`. For example, with nanoarrow
0.9.0 installed by the caller:

```python
import nanoarrow as arrow
from mizume_arrow_cents import aggregate

zones = arrow.c_array([1, 1, None], arrow.int32())
amounts = arrow.c_array([1.25, -0.25, 3.0], arrow.float64())
print(aggregate([(zones, amounts)]))
```

The result is an immutable tuple of `ZoneTotal(zone, trips, known_totals,
total_cents)` values. Numeric zones are in ascending order, with the
NULL zone (`None`) last. Every value in `total_cents` is an exact Python
integer. Limit each input batch to `mizume_arrow_cents.MAX_BATCH` rows.
The consumer can run [wheel_client.py](wheel_client.py) with only
nanoarrow and the installed package to verify this boundary.

### Pass record batches directly

Wheel 0.2.0 adds `aggregate_batches` for iterables of record batches.
Each batch exports its Arrow schema and array as capsules. It must have
one field named `PULocationID` (`int32`) and one named `total_amount`
(`float64`). Other fields and the order of the fields are immaterial.
The projection is checked again for each batch. An error yields no
aggregate state.

```python
import pyarrow.parquet as parquet
from mizume_arrow_cents import MAX_BATCH, aggregate_batches

with parquet.ParquetFile("2025-01.parquet", page_checksum_verification=True) as file:
    totals = aggregate_batches(file.iter_batches(batch_size=MAX_BATCH))
```

Record batches must have offset zero and no null parent rows. The two
selected children may have separate offsets and validity bitmaps.
Primitive selected fields and the parent must have no schema metadata.
The producer owns the buffers until the extension releases their parent.
For a stream with no emitted batches, check a separate declared schema
when it is part of the input contract. The Parquet command above in
[Build and run](#build-and-run) checks its declared schema even when empty.

The existing `aggregate` entry point retains its pair-of-arrays interface.
Install the new wheel in the same environment and rerun
[wheel_client.py](wheel_client.py). Run [wheel_batch_client.py](wheel_batch_client.py)
there to check the added entry point with nanoarrow and without PyArrow.
