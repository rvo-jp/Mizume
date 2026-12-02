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
