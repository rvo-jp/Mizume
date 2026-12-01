# Generate synchronous byte-range bindings from a checked SPG signature
<!-- authority: agent -->

The generator reads a public signature and transitive effects from Mizume
and checks the direct C export declaration. The generated header names
the arguments, applies declared range limits and rejects overlap with a
writable span. It calls the compiled consumer synchronously and returns
an owned scalar. The C caller owns the argument storage and the
destination of that scalar. Both must be valid, and the scalar destination
must be outside the borrowed spans. The range checks do not establish
physical allocation length or allow extending the provider's lifetime.

For Arrow, the caller lends the primitive column's values and validity,
plus the local count buffers. The same archive still supplies and releases
the batch. The build verifies that the linked stream graph has the same
parameter IDs, order, types, C signature and effects as the batch graph
used to generate the header. For SQLite, the host checks the selected
columns are BLOBs and calls the consumer before stepping its statement
again. Only the returned lengths and fingerprint are retained, and no
second copy of the borrowed input bytes is made by the binding.
[Arrow C Data](https://arrow.apache.org/docs/format/CDataInterface.html)
and [SQLite borrowed values](https://sqlite.org/c3ref/column_blob.html).

Build the [stream trial](../parquet_stream_scope/README.md) with
`--generated-loan` on the construction step. Run its full-file verifier.
The following additional probe checks caps, NULL with a positive length,
overlap rejection before output writes and valid adjacent spans.

```sh
clang -std=c17 -O2 -Wall -Wextra -Werror -I "$arrow_work" \
  benchmarks/native/foreign_loan_binding/range_probe.c \
  "$arrow_work/parquet-stream.dylib" -Wl,-rpath,"$arrow_work" -o "$arrow_work/range-probe"
"$arrow_work/range-probe"
```

For the SQLite verification, use the two approved MBTA inputs, the same
pinned SQLite library and the native writer from the
[fixed SQLite catalog trial](https://github.com/rvo-jp/Mizume/tree/010edddc4ed7f99e5ed55d2fbc9ed18985d76d05/benchmarks/files/sqlite_live_catalog).
Set `sqlite_checkout` to its checkout and `sqlite_include` to the
amalgamation directory. Build and link the original and reordered
exports into two consumers, using fresh work directories.

```sh
python3 -m benchmarks.native.foreign_loan_binding.sqlite_consumer "$mizume" "$normal"
python3 -m benchmarks.native.foreign_loan_binding.sqlite_consumer "$mizume" "$reordered" \
  --reverse-same-typed-arguments
for work in "$normal" "$reordered"; do
  clang -std=c17 -O3 -Wall -Wextra -Werror -I "$work" -I "$sqlite_include" \
    benchmarks/native/foreign_loan_binding/sqlite_reader.c "$work/catalog-row.dylib" "$sqlite_library" \
    -Wl,-rpath,"$work" -Wl,-rpath,"$(dirname "$sqlite_library")" -o "$work/catalog-reader"
done
python3 -m benchmarks.native.foreign_loan_binding.verify_sqlite \
  "$normal/catalog-reader" "$reordered/catalog-reader" "$sqlite_library" \
  "$sqlite_checkout" "$mbta_inputs" "$catalog_update"
```

GNU/Linux uses the corresponding `.so` library names. This controlled
mutation swaps two identical ABI types while leaving their names and
semantic meanings intact. The public C prototype is identical. Rebuilding
the generated caller after the swap preserves the report. Reusing the
old positional source call with the new implementation still compiles
and yields different per-row summaries. This result applies to generated
source bindings rebuilt with the changed SPG. Existing binaries would
still need their original ABI contract or an explicit migration.
