# Resolve shared-library SHA-256 compression in the AArch64 GNU loader
<!-- authority: agent -->

This experiment keeps the C entry point and its saved cases. The GNU ELF loader selects an internal compression function for the shared object. On AArch64, the first argument of the GNU indirect function resolver includes the `AT_HWCAP` bits. The resolver reads bit 6 and returns a local function address. Only the complete, unpadded 64-byte input can reach the instruction implementation. [Arm AArch64 System V ABI §9.4.1](https://github.com/ARM-software/abi-aa/blob/main/sysvabi64/sysvabi64.rst#gnu-c-library-ifunc-interface) · [glibc indirect functions](https://www.sourceware.org/glibc/manual/latest/html_node/Indirect-Functions.html)

Build this source and the portable `585916bb` and lazy `de5d3fe3` compilers on GNU/Linux arm64 with `cargo build --locked --release` and separate target directories. Build the independent Rust archive with the lockfile in [`../sha256_buffer/rust`](../sha256_buffer/rust). Pass the public v0.3.0 source attachment and the Git v2.52.0 source tar from the [per-member digest replay](https://github.com/rvo-jp/Mizume/tree/ac01eb2818f0633a7977c3b3a07157a1046575c3/benchmarks/files/tar_member_digests). The Git archive SHA-256 is recorded with the measurements on main.

```sh
python3 -m benchmarks.native.sha256_ifunc.verify \
  --ifunc "$ifunc" --portable "$portable" --lazy "$lazy" --rust "$rust_archive" \
  "$source_gzip" "$git_source_tar"
```

One linked C++ executable is copied beside each `libsha.so` and reused without relinking. The timed region begins after reading the input and includes the complete buffer API call. It excludes loader, process startup, and file I/O. The saved results include each trial. The runner also checks the actual ELF exports, dependencies, local IFUNC relocation and resolver instructions. It uses instrumented copies of captured IR to observe native block calls with the SHA2 test enabled and forced to zero. That check is distinct from executing on a CPU without SHA2.

Optionally pass `--glibc-library-dir` to an extracted Debian Bookworm arm64 `libc6` library directory containing `ld-linux-aarch64.so.1` and `libc.so.6`. The C loader probe tests `dlopen(RTLD_NOW)` with the original shared artifact via the installed loader and via the older one. This trial covers a final shared link performed by Mizume. The comparison also checks that the portable compiler and IFUNC candidate emit byte-identical static archives and objects.
