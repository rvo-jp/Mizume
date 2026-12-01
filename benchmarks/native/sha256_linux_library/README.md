# GNU/Linux arm64 library capability experiment
<!-- authority: agent -->

The trial compiler caches the Linux arm64 SHA2 capability on the first complete, unpadded block inside each linked output. Simultaneous first calls may query libc independently. Warm calls use the same atomic cache. A missing capability keeps the portable SPG implementation.

Run this experiment on GNU/Linux arm64 with Clang, the usual glibc runtime, and a C++17 compiler. The linker control only removes a reported capability. It also adds a counter to a copy of the compiler's emitted hardware helper to observe which path runs.

```sh
python3 -m benchmarks.native.sha256_buffer.routes "$candidate" --libc-cache
python3 -m benchmarks.native.sha256_linux_library.verify "$candidate"
python3 -m benchmarks.native.sha256_buffer.verify "$portable" "$release_tar" "$git_tar" \
  --compare-compiler "$candidate" --rust "$rust_archive"
```

Build the Rust control and obtain the inputs as described in the [buffer comparison](../sha256_buffer/README.md). The portable compiler used on Debian is `585916bb`. Tests cover the object, static archive and shared library. The first-call concurrency and forced portable path are checked on the final executable linking the object or static archive.

The trial assumes the standard `getauxval` binding. A production managed link should account for C boundary declarations and pinned archive definitions of this name. A consumer linking a standalone object or static archive owns that final symbol resolution.
