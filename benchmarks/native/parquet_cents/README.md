# Sum stored Parquet totals as exact integer cents
<!-- authority: agent -->

The native command `parquet-zone-cents INPUT OUTPUT` projects
`PULocationID:int32` and `total_amount:double` from every row group. Its
CSV contains the populated locations in numeric order and a final NULL
location if present. Columns are `location_id,trips,known_totals,total_cents`.
NULL amounts add a trip and contribute neither an observed amount nor
money. Valid non-NULL locations range from 1 to 265. The scanner requires
an ordinary local file and checks data pages with stored checksums in the
selected columns.
[NYC TLC field definitions](https://www.nyc.gov/assets/tlc/downloads/pdf/data_dictionary_trip_records_yellow.pdf).

Each finite binary64 amount is interpreted as the exact stored rational.
Its magnitude is scaled by 100 and rounded to the nearest integer cent;
an exact halfway value rounds to even. A non-finite or out-of-range
signed64 result rejects the input. The negative zero amount contributes
zero. In particular, a stored `0.015` rounds to 1 cent, and the exact
binary64 `0.125` rounds to 12 cents. No intermediate floating-point
multiplication is used. The converter extracts exponent and fraction from
two little-endian words. For the normal significand `M` and biased
exponent `E`, the unrounded absolute cents are
`25 * M * 2^(E-1073)`.

Mizume sums each zone as two 64-bit words with sign extension and carry.
The host starts with zero, passes separate old and new states, and bounds
the total accepted rows by the Parquet metadata's nonnegative signed64
row count. For any order or prefix, the absolute sum is less than
`2^126`, so the signed128 state is exact. The batch returns the next
state only after all rows succeed. Arrow owns the input arrays, with
separate validity bit offsets for each column. The host leaves its old
output in place until successful EOF, row count, close, staging write,
sync and close. The final rename is atomic for a caller-controlled local
destination. The report represents the selected columns and bound input
format. It does not establish all-file integrity, concurrent publication
semantics or persistence across power loss.

Use the [NYC TLC January 2025 file](https://www.nyc.gov/site/tlc/about/tlc-trip-record-data.page)
with SHA-256 `9af277e4c0d3f9deb30644da822981e1e7df6af58313170fd3aa8a474485488a`,
v0.5.0 Mizume, Clang, Python 3.13, PyArrow 24.0.0 and DuckDB 1.4.3.
Use an empty work directory.

```sh
arrow_lib="$(python3 -c 'import pyarrow; print(pyarrow.get_library_dirs()[0])')"
python3 -m benchmarks.native.parquet_cents.construction "$mizume" "$work"
clang++ -std=c++20 -O3 -Wall -Wextra -Werror -isystem "$arrow_lib/include" -I "$work" \
  benchmarks/native/parquet_cents/client.cpp "$work/parquet-cents.dylib" \
  "$arrow_lib/libarrow.2400.dylib" "$arrow_lib/libparquet.2400.dylib" \
  -Wl,-rpath,"$arrow_lib" -Wl,-rpath,"$work" -o "$work/parquet-zone-cents"
"$work/parquet-zone-cents" "$parquet" "$report"
python3 -m benchmarks.native.parquet_cents.verify \
  "$work/parquet-zone-cents" "$work/parquet-cents.dylib" "$parquet"
```

GNU/Linux uses `parquet-cents.so`, `libarrow.so.2400` and
`libparquet.so.2400`. The timings compare the same executable's SPG and
optimized C++ paths, with the same decoder, exact rounding, output format
and file operations. The independent verifier uses DuckDB to read the
original binary64 values and Python's unbounded integer ratios to
compute the expected report. The boundary cases include different
validity offsets in the two arrays, negative and wide totals, rejected
late rows and a damaged selected page.

The native numeric ABI and the different nonzero validity offsets can
also be checked without a Parquet decoder or C++ driver. To do so,
publish the graph using the same construction step and run:

```sh
python3 -m benchmarks.native.parquet_cents.verify_numeric "$work/parquet-cents.so"
```

Use `parquet-cents.dylib` on macOS. This check uses the native library
and an independent integer-rational conversion. Checking the complete
file-to-report workflow still requires the independent decoders.

## Hand off the input identity and report together

`monthly` wraps the same scanner in a file publication experiment. The
consumer supplies an approved month and SHA-256. The publisher copies
and hashes the input into a private directory on the output filesystem
before it opens any data with Arrow. The scanner receives that private
snapshot. The file replaced at the end includes the month, policy ID,
approved input SHA-256, CSV SHA-256 and exact CSV text, so the reader can
obtain all of them through one open file. Use a controlled destination
with a single publisher. The approved tuple and scanner come from
trusted sources. The month is an approval label supplied by the
consumer. The test checks consistency of the local file replacement and
does not establish persistence through a power failure.

For a handoff across schema versions, obtain the December 2024 and
January 2025 Yellow Taxi Trip Records from [the TLC data page](https://www.nyc.gov/site/tlc/about/tlc-trip-record-data.page).
Place them at `2024-12.parquet` and `2025-01.parquet` in the same folder.
The independent verifier pins both inputs. Build the scanner above
with [Mizume v0.7.0](https://github.com/rvo-jp/Mizume/releases/tag/v0.7.0)
and build [sha256-export](../../../apps/sha256-export/README.md) with the
same compiler. The C++ comparison uses the same build command with these
changes.

- Add `-DPARQUET_CENTS_CPP_ONLY`.
- Remove the `parquet-cents` library from the link and name the executable
  `parquet-zone-cents-cpp`. Both builds use the generated layout header.

```sh
python3 -m benchmarks.native.parquet_cents.verify_monthly \
  "$inputs" "$work/parquet-zone-cents" "$work/parquet-zone-cents-cpp" "$sha256_export"
```

To publish one file with the approved January input from the example:

```sh
python3 -m benchmarks.native.parquet_cents.monthly \
  "$work/parquet-zone-cents" "$inputs/2025-01.parquet" "$work/report.json" \
  2025-01 9af277e4c0d3f9deb30644da822981e1e7df6af58313170fd3aa8a474485488a \
  --sha256-export "$sha256_export"
```

The comparison stages and hashes the input in one pass with Python
and runs the C++-only scanner. Both use Arrow 24.0.0 and the same
publication code. The independent oracle uses DuckDB 1.4.3 and
integer-rational rounding to check both reports.

## Borrow the columns directly from PyArrow

Build the existing numeric library with Mizume v0.11.0 and use the same
approved two months. This verifier runs on little-endian 64-bit hosts.
It keeps each PyArrow array alive through the synchronous C call and
passes the existing values and validity buffers, with exact byte spans
for each slice. The output states are separate Python-owned memory.
The verifier commits the new state after the native call succeeds.

```sh
python3 -m benchmarks.native.parquet_cents.construction "$mizume" "$work"
python3 -m benchmarks.native.parquet_cents.python_buffers \
  "$work/parquet-cents.dylib" "$parquet_inputs"
```

Use `.so` on GNU/Linux. DuckDB independently reads the original two
columns and Python integer ratios reproduce the report. The nullable
boundary test slices the two parent arrays at offsets 9 and 13 and
passes them through the standard PyCapsule handoff once. It checks that the
buffer addresses stay identical, rejects another use of the same capsules,
and verifies the native state produced with those different bit windows. The
copy observation applies to the C call boundary. Parquet decoding
still runs in PyArrow, and the trusted Python program owns the buffers
and the input file.
