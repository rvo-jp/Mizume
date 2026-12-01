# Decode verified gzip bytes for positioned reads
<!-- authority: agent -->

This experiment validates the C side of the resource boundary for the release comparison. The caller owns the compressed bytes and calls `verified_gzip_open` after verifying their digest. The adapter uses the bytes only during acquisition. It accepts one complete gzip member, requires the full input to be consumed, and observes a caller-supplied output limit up to 64 MiB. A successful acquisition holds a private, close-on-exec temporary descriptor outside the standard streams. Callers can read exactly the requested range by offset and release the resource without exposing a path. A failed decode exposes no readable range.

The test uses the actual source archives attached to [v0.3.0](https://github.com/rvo-jp/Mizume/releases/tag/v0.3.0) and [v0.4.0](https://github.com/rvo-jp/Mizume/releases/tag/v0.4.0). It checks the SHA-256 of each input and compares the complete expanded bytes with Python. For each file it also tests failing bounds, a one-byte-too-small output limit, a missing trailer byte, a bad CRC, trailing bytes, concatenated members and non-gzip input.

```sh
clang -std=c17 -O2 -Wall -Wextra -Werror -dynamiclib \
  benchmarks/native/verified_gzip_range/archive.c -lz -o "$temporary/libgzip_range.dylib"
python3 -m benchmarks.native.verified_gzip_range.verify \
  "$temporary/libgzip_range.dylib" "$old_source_gzip" "$new_source_gzip"
```

Run the same command with `--closed-stdin` to check the descriptor boundary. The adapter is exercised through its C ABI. Wiring it into a native Mizume artifact and choosing the versioned zlib dependency remain part of that product work.
