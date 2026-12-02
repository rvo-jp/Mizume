# Export an owned Arrow result
<!-- authority: agent -->

This Research B prototype projects the result of the existing taxi census
into a named Arrow batch. The SPG checks the aggregate layout and each field,
orders known zones before the unknown zone, and emits only zones with trips.
The Arrow adapter allocates and owns its result. Callers can release the
schema and array independently, keep two results live, and reuse the original
aggregate storage. The adapter stays loaded while its release callbacks are
in use. [C Data ownership](https://arrow.apache.org/docs/format/CDataInterface.html#memory-management)

The four columns are `location_id` (nullable int32), `trips` (uint64),
`known_totals` (uint64), and `total_cents` (decimal128 with precision 38 and
scale 0). With at most 2⁶³−1 rows and signed 64-bit cents per row, the
magnitude of a result from the original pipeline is at most
2⁶³ × (2⁶³−1), which fits 38 digits. The projection also checks the range
of the encoded signed 128-bit input, so a malformed aggregate cannot
produce an out-of-range decimal.

## Reproduce

Issue the projection with the public arm64 compiler from Mizume v0.13.0.
Install Apache nanoarrow 0.9.0 (commit
`9fad80292360d0f3978264c11ba865ccc94020d8`) with a position-independent
static library into `$nanoarrow`. Build from this checkout with an absolute
scratch path.

```sh
python3 -m benchmarks.native.arrow_cents_output.project "$mizume" "$work/project"
cc -O2 -fPIC -shared -I "$work/project" -I "$nanoarrow/include" \
  benchmarks/native/arrow_cents_output/export.c "$work/project/libresult.a" \
  "$nanoarrow/lib/libnanoarrow_static.a" -o "$work/result.so"
```

Use the [existing 0.2.0 aggregation wheel](../arrow_cents_python/README.md),
PyArrow 24.0.0, DuckDB 1.4.3 and cffi 2.0.0. Name the official NYC Yellow
Taxi Parquet attachments `2024-12.parquet` and `2025-01.parquet` under
`$inputs`. The verifier checks the attachment hashes. It compares the
native result with the existing Python projection and with independent
DuckDB and Python integer arithmetic on the original input.

```sh
python3 -m benchmarks.native.arrow_cents_output.verify "$work/result.so" "$inputs" \
  --state-dir "$work/aggregates"
```

Compile `consumer.cc` against Arrow C++ 24.0.0 and the same result library
to read both exported batches and generate the existing CSV. It reads the
two saved aggregate states and keeps both Arrow results after its input
storage has gone away. On macOS and Debian arm64, the results matched the
independent reports for 7,143,597 input rows. The ordinary lifetime test
also verifies both release orders and moving an Arrow base structure.

## Allocation failure

The Arrow schema and result pass the ordinary lifetime checks.
Simulating allocator failure on Linux with
`lifetime.c -DTEST_FAILED_ALLOCATIONS`, address and undefined-behavior
sanitizers, and linker wrapping for `malloc`, `realloc` and `calloc`
exposed allocation and cleanup defects in nanoarrow. Local checks for an
unchecked allocation and a temporary view cleanup still left a leak in
the child allocation path. This adapter is a research artifact. Its
ordinary verification results establish the SPG projection and consumer
interchange; the allocation result prevents adoption of this dependency
in a distribution. [Pinned dependency implementation](https://github.com/apache/arrow-nanoarrow/blob/9fad80292360d0f3978264c11ba865ccc94020d8/src/nanoarrow/common/array.c)
