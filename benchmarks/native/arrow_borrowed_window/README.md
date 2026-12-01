# Borrow an Arrow int32 window for a native summary
<!-- authority: agent -->

The C++ host reads the first 4,096 or 65,536 `PULocationID` values from
the NYC TLC January 2025 Parquet file with Arrow C++ 24.0.0. It keeps each
Array alive and passes its existing value and validity buffers to a
published Mizume function. The only result is the owned count and a
32-bit fingerprint. A second array for each size has nonzero bit origin
and NULLs. The validity byte sequence can include bits on either side of
the requested window. The function consumes only the requested bits and
skips the value bytes for NULL cells.

The host checks physical buffer extents through the Arrow C++ API.
Mizume checks the logical length and origin at the call boundary.
The caller supplies live, immutable buffers. The original array is
not copied, and this interface cannot return a reference to the caller.
The two SPGs are built by structural operations and published after eight
retained requirements each. The getter arm binds the exact native archive.

Use a 64-bit little-endian macOS or GNU/Linux host, Clang, Python 3.13,
PyArrow 24.0.0 and DuckDB 1.4.3. Obtain the January 2025 yellow taxi file
from [NYC TLC](https://www.nyc.gov/site/tlc/about/tlc-trip-record-data.page).
The independent checker verifies its SHA-256 before using DuckDB to
decode the same column and compare both real fingerprints. The exact file
also appears in the [Arrow ownership trial](https://github.com/rvo-jp/Mizume/tree/221539ae0e86c55f164b1e08c094ae7eaea4f7ba/benchmarks/native/arrow_stream_lifetime).

```sh
arrow_lib="$(python3 -c 'import pyarrow; print(pyarrow.get_library_dirs()[0])')"
arrow_include="$arrow_lib/include"
python3 -m benchmarks.native.arrow_borrowed_window.construction "$mizume" "$work"
clang++ -std=c++20 -O3 -Wall -Wextra -Werror -isystem "$arrow_include" -I "$work" \
  benchmarks/native/arrow_borrowed_window/client.cpp "$work/control.o" \
  "$work/arrow-window.dylib" "$work/arrow-cells.dylib" \
  "$arrow_lib/libarrow.2400.dylib" "$arrow_lib/libparquet.2400.dylib" \
  -Wl,-rpath,"$arrow_lib" -Wl,-rpath,"$work" -o "$work/window-client"
python3 -m benchmarks.native.arrow_borrowed_window.verify "$work/window-client" "$parquet"
```

GNU/Linux uses `arrow-window.so`, `arrow-cells.so`, `libarrow.so.2400`
and `libparquet.so.2400`. The same four functions operate on the same
resident buffer ranges in each trial. Each timed round processes
1,048,576 rows per function. All 24 function orders are used. C and C++
use Clang `-O3`, and the Mizume libraries use the compiler's standard
native settings. A caller invokes each whole-window function through
a function pointer. The per-cell functions both invoke the same
non-inlined C getter, which accepts the value and bitmap spans, bit
origin and cell index. This ABI differs from the opaque-handle getter
in the earlier Arrow ownership trial. The recorded time excludes the
opening, Parquet decoding, allocation and input extent checks done by
the host before measuring each resident window.
