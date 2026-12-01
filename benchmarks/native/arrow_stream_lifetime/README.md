# Hold two Arrow batches after the producer closes
<!-- authority: agent -->

The two consumers receive an Arrow C Stream from a caller that owns the
observation buffer. The stream returns record batches with one signed int32
column. Each acquired array owns its release independently of the producer.
The adapter retains only descriptors and borrows cell bytes. The program
computes the two row counts and order-sensitive fingerprints in Mizume and
writes the report after cleanup. The Parquet producer is supplied by Arrow.
[Arrow result lifetimes](https://arrow.apache.org/docs/format/CStreamInterface.html#result-lifetimes)

The matched control calls the explicit stream action inside its resource
scope. The research version independently declares the two acquisitions and
uses `release_acquire_source` on the second acquisition. Its normal path
releases the stream and frees the owner handle before reading the batches.
The caller still owns the observation buffer. Both use the same static
adapter, getters and Parquet input. The adapter's acquisition returns NULL
on EOF or an error and stores a status on the still-live owner.

The current draft allows early release for a void-release source in
terminal position within its body, through conditional or nested resource
bodies. The compiler rejects retaining dependents and borrows of the source
in the success branch after early release. A repeated child inside the
source's lifetime, later operations in that body and intervening recovery
blocks are outside the draft. The external implementation's promise that a
child needs the parent only during acquisition is checked against the
declared, fixed archive identity and must hold in the C implementation.

## Reproduce

Use a clean directory with Python 3.13, PyArrow 24.0.0 and DuckDB 1.4.3.
Pass the absolute include directory returned by `python -c 'import pyarrow;
print(pyarrow.get_include())'` as `arrow_include`. The January 2025 file at
[NYC TLC](https://www.nyc.gov/site/tlc/about/tlc-trip-record-data.page) has
SHA-256 `9af277e4c0d3f9deb30644da822981e1e7df6af58313170fd3aa8a474485488a`.

```sh
curl -fsSLo yellow-2025-01.parquet \
  https://d37ci6vzurychx.cloudfront.net/trip-data/yellow_tripdata_2025-01.parquet
cargo build --release --locked
python -m benchmarks.native.arrow_stream_lifetime.construction \
  "$v05_compiler" "$control" "$arrow_include"
python -m benchmarks.native.arrow_stream_lifetime.construction \
  "$draft_compiler" "$candidate" "$arrow_include" --early-release
python -m benchmarks.native.arrow_stream_lifetime.verify \
  "$control/arrow-consumer.dylib" yellow-2025-01.parquet --independent-parquet
python -m benchmarks.native.arrow_stream_lifetime.verify \
  "$candidate/arrow-consumer.dylib" yellow-2025-01.parquet --independent-parquet --early-release
python -m benchmarks.native.arrow_stream_lifetime.structural \
  "$draft_compiler" "$candidate/arrow.spg.json"
```

Use `.so` on GNU/Linux. The independent check compares the extracted
Parquet values against DuckDB. It then checks each report, NULL bitmaps,
nonzero offsets, a live empty batch, early EOF, first or second acquisition
failure, incorrect schema and a short output. Rejection cases keep the report
and track each acquired array's release. The structural checks also compare
the saved graph before and after each rejection.

On macOS, link the native consumer with the Arrow C++ provider to run without
Python.

```sh
clang++ -std=c++20 -O2 -isystem "$arrow_include" -I "$candidate" \
  benchmarks/native/arrow_stream_lifetime/client.cpp "$candidate/arrow-consumer.dylib" \
  "$arrow_lib/libarrow.2400.dylib" "$arrow_lib/libparquet.2400.dylib" \
  -Wl,-rpath,"$arrow_lib" -Wl,-rpath,"$candidate" -o "$candidate/arrow-pair"
env -i PATH='' "$candidate/arrow-pair" yellow-2025-01.parquet
```
