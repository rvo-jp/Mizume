# Two local clients sharing a fixed stop catalog
<!-- authority: agent -->

The trial uses a bounded Unix-domain socket broker with two interchangeable
lookup engines. One engine starts the published Mizume `gtfs-stop-query`
and keeps one request/response in flight even if its client disconnects.
It renews the child before the cumulative session quota when serving a
longer workload. A failed or interrupted exchange retires the child
before another request can use its pipe. Each socket can wait for its own output independently.
The other engine holds one validated immutable catalog image in the
broker and calls the established Mizume C ABI for each lookup. Both
broker implementations are the same Python event loop.

Use the `gtfs-stop-query` from the v0.5.0 compiler and the
[application component](../../../apps/gtfs-stop-query/README.md).
The November 2026 `stops.txt` comes from the second
[approved MBTA release](../../../docs/measurements/gtfs/interactive-line-output/approved-member-ranges.json).
The verifier checks the exact SHA-256 before opening the service.

```sh
python3 -m benchmarks.files.live_stop_sockets.verify "$gtfs_stop_query" "$stops" --maximum
```

For the second engine, prepare `next.mzc` and the static library with
the [fixed image construction](https://github.com/rvo-jp/Mizume/tree/d02796b5c389a871e9d2c73b4a30a370b3d0b9ec/benchmarks/files/catalog_image).
Link the archive into a shared library using the host linker, then replay
the same clients.

```sh
# macOS
clang -dynamiclib -Wl,-force_load,"$work/libcatalog.a" -o "$work/libcatalog.dylib"
python3 -m benchmarks.files.live_stop_sockets.verify \
  "$work/libcatalog.dylib" "$stops" --maximum --image "$work/next.mzc"
```

For GNU/Linux, use `clang -shared -Wl,--whole-archive "$work/libcatalog.a" -Wl,--no-whole-archive -o "$work/libcatalog.so"`.
The verifier keeps the first client's output blocked before and after the
other client's response. It exercises split and coalesced requests,
disconnect and half-close, oversized frames, invalid requests, and an
all rows from the independent CSV reader, and an aggregate workload larger
than the published CLI's individual process
quota. A controlled delayed reply tests that a waiting request cannot
receive the expired query's response. The recorded results concern a fixed catalog and two local
connections.
