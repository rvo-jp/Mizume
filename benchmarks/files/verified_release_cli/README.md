# Scan a gzip source attachment after checking its approved SHA-256
<!-- authority: agent -->

The trial derives the same tar walk as the raw `tar-manifest` and `tar-digests` components, replacing positioned reads with the pinned gzip resource. Every range has a checked length and a separate cumulative budget. Decompression is limited to 64 MiB. The compressed file is stored once in an 8 MiB buffer and the same bytes are lent to the decoder only after SHA-256 verification. The manifest entry accepts a separate trusted SHA-256 for the complete `SHA256SUMS` data, bounded to 64 KiB. It reads all rows and selects the requested digest before opening the payload.

The selected digest uses the same in-memory manifest bytes that were hashed. A single final output write follows successful parsing and release of the foreign resource. The compiler treats the C actions as opaque, so this trial relies on the pinned archive and retained observations for that part of the file contract. The raw `tar-manifest` mode retains its original static file effects and budget.

## Replay on macOS arm64

Build Mizume with `cargo build --locked --release` and get the published source gzip and `SHA256SUMS` for [v0.3.0](https://github.com/rvo-jp/Mizume/releases/tag/v0.3.0) and [v0.4.0](https://github.com/rvo-jp/Mizume/releases/tag/v0.4.0). Keep the two pairs in separate directories. Build zlib v1.3.2 from `da607da739fa6047df13e66a2af6b8bec7c2a498` with `./configure --static` and `make libz.a`. Pass `CC=clang` and `CFLAGS='-std=gnu17 -O2 -Dfdopen=fdopen -Wno-deprecated-non-prototype'` at configure time.

```sh
clang -std=c17 -O2 -Wall -Wextra -Werror -I "$zlib_source" \
  -c benchmarks/native/verified_gzip_range/archive.c -o "$scratch/adapter.o"
libtool -static -D -o "$scratch/verified_gzip.a" "$scratch/adapter.o" "$zlib_source/libz.a"
archive_pin=$(shasum -a 256 "$scratch/verified_gzip.a" | awk '{print $1}')
export MIZUME_NATIVE_ARCHIVES="$scratch/approved-archives"
mkdir -p "$MIZUME_NATIVE_ARCHIVES" "$scratch/scan"
cp "$scratch/verified_gzip.a" "$MIZUME_NATIVE_ARCHIVES/$archive_pin.a"
python3 -m benchmarks.files.verified_release_cli.manifest "$mizume" "$scratch/scan" "$archive_pin"
python3 -m benchmarks.files.verified_release_cli.verify_scan "$scratch/scan/approved-tar-contents" \
  "$old_source_gzip" "$new_source_gzip" --from-manifest
```

The regular-file digest list is compared byte for byte with Python. The wrong approval takes precedence over a missing payload. A truncated payload with the original approval is rejected by SHA-256. The same file with its own deliberately approved digest is rejected later by gzip validation. Each rejection preserves the previous output. To supply the expected payload digest directly, use `scan` in place of `manifest`, the `gzip-tar-contents` executable and the verification command without `--from-manifest`.
