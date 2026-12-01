# Publish a caller-owned SHA-256 buffer API
<!-- authority: agent -->

This experiment builds a C boundary from the same SHA-256 module used by the file CLIs. The resulting declaration accepts read-only input and caller-owned output. A successful call writes 32 bytes and returns zero. A short output or an input larger than 1 GiB returns 65 before writing. The complete digest is calculated before the write, so overlapping input and output are supported. The caller supplies valid memory for the length of each nonempty span and coordinates concurrent access.

Build the portable compiler at `f0b34a09` and the macOS arm64 library candidate at `585916bb` with `cargo build --locked --release`. Build the independent Rust control with the manifest in `rust/` and the same Cargo options.

```sh
python3 -m benchmarks.native.sha256_buffer.verify "$portable" "$release_archive" "$git_source_tar" \
  --compare-compiler "$native" --rust "$rust_archive"
python3 -m benchmarks.native.sha256_buffer.routes "$native" --expect-arm-sha
```

The comparison compiles the same C++ client with the generated C header and each archive. It checks each output and times the digest call after loading the file. The route verification inspects the emitted object, static archive and shared-library paths and checks that direct SPG cases use the portable implementation. It also tries a well-typed change that writes the wrong digest and checks that the candidate is rejected and the last publication is retained. On GNU/Linux, run the same route verification without `--expect-arm-sha`.
