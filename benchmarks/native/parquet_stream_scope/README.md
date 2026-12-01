# Let the graph drive the projected Parquet stream
<!-- authority: agent -->

The [host-driven trial](https://github.com/rvo-jp/Mizume/tree/ec8495f1444845fea0874cbcd727af9aab95b346/benchmarks/native/parquet_zone_count)
opens the Parquet decoder, loops through its batches, lends byte ranges
and checks EOF. This branch gives the batch loop, accepted buffer choice,
expected row count and close check to a second SPG function. It consumes
each array once under an Arrow C Stream resource, borrowing bytes for the
same exported batch transition before releasing the array. The native
adapter returns a scalar event describing one step. The host still opens
the input, supplies the selected Arrow reader, and publishes the report.

The caller owns the private context and two independent 2,128-byte count
buffers. It runs the call serially with a separate nine-byte summary
buffer. The first eight summary bytes are the confirmed row count, or the
absolute 1-based failing row for a zone error. The last byte is the
confirmed buffer index. Use that buffer only when the result is 0.
The C Data Interface supplies valid, immutable memory for each array
until that array is released. C checks the shape, offset arithmetic and
presence of buffers. Actual allocation extents are part of the trusted
producer contract because the Arrow C Data Interface does not expose
them. The Arrow C++ producer supplies the array in this trial.
The callback bridge and its binding to the pure Mizume function are
verified against the selected archive and C header. The kernel treats
calls to the bridge as external effects.
[Arrow result lifetimes](https://arrow.apache.org/docs/format/CStreamInterface.html#result-lifetimes)
and [Arrow C Data Interface](https://arrow.apache.org/docs/format/CDataInterface.html).

Use the same version of Arrow, compiler and NYC TLC file as the
host-driven trial. The following commands are for macOS.

```sh
arrow_lib="$(python3 -c 'import pyarrow; print(pyarrow.get_library_dirs()[0])')"
python3 -m benchmarks.native.parquet_stream_scope.construction "$mizume" "$work" "$arrow_lib/include"
clang++ -std=c++20 -O3 -Wall -Wextra -Werror -DMZ_GRAPH_STREAM \
  -isystem "$arrow_lib/include" -I "$work" benchmarks/native/parquet_zone_count/client.cpp \
  "$work/parquet-stream.dylib" "$arrow_lib/libarrow.2400.dylib" "$arrow_lib/libparquet.2400.dylib" \
  -Wl,-rpath,"$arrow_lib" -Wl,-rpath,"$work" -o "$work/parquet-zone-count"
clang++ -std=c++20 -O3 -Wall -Wextra -Werror \
  -isystem "$arrow_lib/include" -I "$work" benchmarks/native/parquet_stream_scope/probe.cpp \
  "$work/parquet-stream.dylib" "$arrow_lib/libarrow.2400.dylib" \
  -Wl,-rpath,"$arrow_lib" -Wl,-rpath,"$work" -o "$work/stream-probe"
"$work/stream-probe"
python3 -m benchmarks.native.parquet_zone_count.verify \
  "$work/parquet-zone-count" "$work/parquet-stream.dylib" "$parquet" --graph-scope --rounds 12
```

GNU/Linux uses `parquet-stream.so`, `libarrow.so.2400` and
`libparquet.so.2400`. The host chooses the graph route with
`--graph-stream`, and can run the unchanged C++-driven routes with the
same library and Arrow binaries. The focused probe verifies that the
close is attempted once and its error prevents success. It also checks
read failures, declared counts that differ from actual EOF, empty batches,
a sliced array with NULL, a schema mismatch and a short output.
