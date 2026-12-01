# Count NYC TLC pickup zones in a whole Parquet file
<!-- authority: agent -->

`parquet-zone-count INPUT OUTPUT` accepts a regular Parquet file with one
top-level signed int32 `PULocationID`. It reports the populated IDs as
`location_id,trips` in numeric order, followed by a `NULL` row when there
are NULLs. The accepted non-NULL IDs are 1–265. IDs 264 (Unknown) and 265
(Outside of NYC) remain distinct from a NULL field. A valid zero-row
file produces only the header.
[NYC TLC data dictionary](https://www.nyc.gov/assets/tlc/downloads/pdf/data_dictionary_trip_records_yellow.pdf)
and [zone table](https://d37ci6vzurychx.cloudfront.net/misc/taxi_zone_lookup.csv).

Arrow C++ opens the file and projects only the requested column from all
row groups. It validates the selected pages' checksums when present.
The native client accepts a successful end of stream only if the observed
row count matches the metadata. It decodes the input into Arrow batches
and lends the relevant value and validity spans to the Mizume function.
That function verifies span sizes and bit origin, ignores value bits for
NULL rows, and uses an inline array to accumulate counters. The current
and next states are disjoint, caller-owned, 2,128-byte buffers containing
unsigned little-endian 64-bit counters. The next buffer is written only
when the function has verified every row and increment. The host commits
that state by swapping the buffers on success.

The report is finalized after closing the reader and its input. The driver
writes and syncs an exclusive file in the destination directory, then
closes and renames it. It expects an input and a destination directory
controlled by the caller for the duration of the run. Before replacement,
a failure leaves the prior destination in place. A new report uses the
private staging file's mode. The trial covers the projected column and
does not measure resilience to machine power loss.
Status 64 indicates invalid arguments, 65 input or data rejection, and
74 failure to publish. Success has status 0 and emits no stream data.

Build with a little-endian 64-bit host, Clang, the published v0.5.0
Mizume compiler and the Arrow C++ binaries from PyArrow 24.0.0.
Use a fresh output directory. The following commands are for macOS.

```sh
arrow_lib="$(python3 -c 'import pyarrow; print(pyarrow.get_library_dirs()[0])')"
python3 -m benchmarks.native.parquet_zone_count.construction "$mizume" "$work"
clang++ -std=c++20 -O3 -Wall -Wextra -Werror -isystem "$arrow_lib/include" -I "$work" \
  benchmarks/native/parquet_zone_count/client.cpp "$work/parquet-zones.dylib" \
  "$arrow_lib/libarrow.2400.dylib" "$arrow_lib/libparquet.2400.dylib" \
  -Wl,-rpath,"$arrow_lib" -Wl,-rpath,"$work" -o "$work/parquet-zone-count"
"$work/parquet-zone-count" "$parquet" "$report"
python3 -m benchmarks.native.parquet_zone_count.verify \
  "$work/parquet-zone-count" "$work/parquet-zones.dylib" "$parquet"
```

GNU/Linux uses `parquet-zones.so`, `libarrow.so.2400` and
`libparquet.so.2400`. The verifier uses DuckDB 1.4.3 and requires the
[January 2025 yellow taxi file](https://www.nyc.gov/site/tlc/about/tlc-trip-record-data.page)
with SHA-256 `9af277e4c0d3f9deb30644da822981e1e7df6af58313170fd3aa8a474485488a`.
It compares every output byte with an independent SQL result and records
the libraries loaded at runtime. Faults
include out-of-domain values and a corrupt selected page after successful
earlier batches. The directly implemented C++ control runs through the
same Arrow reader, output format and publication code. Its `--reference`
switch and `--batch-size` flags are available for the comparison.
