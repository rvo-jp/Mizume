# Checks and comparisons for native SHA-256
<!-- authority: agent -->

Build the host-target compiler with `cargo build --locked --release`. The macOS comparison uses compiler commit `ac8d74ee0259b23397e562b4b9bdc7e257cef43b` and the GNU/Linux arm64 comparison uses `f0b34a093996c8e3bbd73ae6314ecff2e73eb211`. The portable compiler control for both comparisons is `2bfc194150775bb2a83c39aed9eca3ba358b440c`. Each compiler takes identical application components and SHA-256 module snapshots. Use absolute paths to the executables.

## Compare the emitted instructions and portable translation

Run the command for the current platform.

```sh
python3 -m benchmarks.files.sha256_acceleration.probe "$candidate"  # macOS arm64
python3 -m benchmarks.files.sha256_acceleration.linux "$candidate"  # GNU/Linux arm64
```

The probes capture LLVM IR from ordinary deliveries. An independent driver compares compression from 4,096 arbitrary states and 198 inputs at a page boundary with the exact portable function. On GNU/Linux, the target Clang, binutils and zlib development headers are needed. A linker wrapper limits the real `AT_HWCAP` and counts queries. Instrumented copies record which hardware functions are reached for SHA, CRC and the combination. The installed compiler is also tested against a pinned archive defining the `getauxval` symbol.

## Compare application CPU time and output

Use the public v0.3.0 attachments with `SHA256SUMS`. Create the three uncompressed tar inputs following the [fixed archive generation commands](https://github.com/rvo-jp/Mizume/tree/0c2303a4d623163a48b80d5930ae169cdd0c12a8/benchmarks/files/tar_git_variants). The tar comparison uses the exact component and reference at [72af95fd](https://github.com/rvo-jp/Mizume/tree/72af95fd4ad1c9c5e3f2d84f10413f83b35a99d6/benchmarks/files/tar_member_digests). Supply that checkout as `tar_study`.

Build the three Rust controls with `cargo build --locked --release --manifest-path` and the manifests under the `rust` subdirectories of [SHA-256](https://github.com/rvo-jp/Mizume/tree/c20fd2a00f420ce5b1233b63835ed0377abfcae7/benchmarks/files/sha256), [checked copying](https://github.com/rvo-jp/Mizume/tree/4ef4ffe946b44d4b158e2e733760bddf4e40d983/benchmarks/files/sha256_export) and the tar comparison.

```sh
python3 -m benchmarks.files.sha256_acceleration.compare \
  "$portable" "$candidate" "$rust_file" "$rust_export" "$rust_tar" "$tar_study" \
  "$release_assets" "$git_tar" "$libzip_tar" "$release_tar"
```

The driver checks the graph digests and retained-example counts before timing. It cycles the three binaries after one warm-up, verifies every result independently and reports seven measurements per file. GNU/Linux CPU timings come from arm64 virtualization on Apple M1.
