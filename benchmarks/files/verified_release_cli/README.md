# Compare two approved gzip source attachments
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

## Run the two-version comparison

Use the build setup above with this variant, then run the resulting executable in a directory containing the inputs and a distinct report destination.

```sh
python3 -m benchmarks.files.verified_release_cli.diff "$mizume" "$scratch/diff" "$archive_pin"
"$scratch/diff/release-diff" \
  "$old_sums" "$approved_old_sums_sha256" mizume-0.3.0-source.tar.gz "$old_source_gzip" \
  "$new_sums" "$approved_new_sums_sha256" mizume-0.4.0-source.tar.gz "$new_source_gzip" \
  report.tsv
python3 -m benchmarks.files.verified_release_cli.verify_diff "$scratch/diff/release-diff" \
  "$input_directory" --maximum-profile
```

Obtain each approved manifest digest from a trusted source before running the comparison. The test input directory holds `v0.3.0/` and `v0.4.0/`, each with the published checksum file and source attachment. The executable uses the four input files and its temporary spool. Its tests run it outside the construction directory with an empty executable search path.

The report starts with `release-diff` and the format version `1`, followed by `old` and `new` rows. Each records the attachment name, the verified manifest SHA-256 and the verified attachment SHA-256. Change rows are sorted by the relative byte path and begin with `A` (added), `D` (removed) or `M` (modified). Modification rows identify `content`, `mode` or `content+mode` in a separate field. Comparison removes the exact attachment basename followed by a slash and uses the resulting tar name as a byte key. Files are never extracted. A directory or link becoming a regular file counts as an addition, and the reverse counts as a removal. The Git PAX commit comment is excluded from the report. The attachment and two digests identify the compared bytes.

Each checksum file is limited to 64 KiB, each compressed attachment to 8 MiB, and each expanded archive to 64 MiB. Only a complete single gzip member without trailing data is accepted. A separate 64 MiB cumulative positioned-read budget covers each expanded side. Each side can list up to 8,192 tar members and is assigned a separate 2,786,064-byte index slot including the attachment digest. The report is bounded to 5 MiB. The scanner rejects a repeated normalized path in either version. The raw header-only listing keeps its separate 5 MiB positioned-read budget.

Success replaces the named report after the two inputs are checked and closed, and the comparison completes. Point the report at a destination independent of the four inputs, since a successful save replaces the named file. The independent check compares the exact result against the published pair, exercises shuffled input, deletion, mode-only changes and combined changes, and verifies that failures on the later input keep an existing report. It also tests a pair with 8,192 members per side and the next member above the limit.
