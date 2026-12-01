# Hash files inside a source tar
<!-- authority: agent -->

This comparison uses the existing positioned-read operations and the SHA-256 module. The driver constructs a variant from the checked-in `tar-manifest` component in a temporary directory. The variant app adds a digest column to a source tar manifest. It opens the source tar once, reads the content of regular files without extracting them, and publishes the complete manifest on success. The variant has a cumulative read cap of 64 MiB.

Use the fixed [Mizume v0.3.0](https://github.com/rvo-jp/Mizume/releases/tag/v0.3.0), [Git v2.52.0](https://github.com/git/git/tree/9a2fb147f2c61d0cab52c883e7e26f5b7948e3ed) and [libzip v1.12.1](https://github.com/nih-at/libzip/tree/8e037534ccd62f444abbe4ce265443ee74bbfeb3) source archives using the prefixes described in the [Git replay](https://github.com/rvo-jp/Mizume/tree/0c2303a4d623163a48b80d5930ae169cdd0c12a8/benchmarks/files/tar_git_variants). Use the compiler from `978538be545cacd01c553b81f7ff649841380e39` to replay the portable baseline. Build the Rust comparison using the Cargo.lock under `rust/`.

```sh
python3 -m benchmarks.files.tar_member_digests.verify "$mizume" "$source_tar" "$git_tar" "$libzip_tar" --rust "$rust"
python3 -m benchmarks.files.tar_member_digests.compare_hw "$mizume" "$rust" "$git_tar" "$source_tar"
```

The second command captures the LLVM from an ordinary delivery on macOS arm64. It builds independent variants that substitute raw full-block compression or all complete blocks in a window. The SHA padding and final digest use the portable implementation. Every timed output is compared with the one obtained from Python's tarfile reader and SHA-256. To count reads, build `pread_meter.c` with `clang -dynamiclib` and set `DYLD_INSERT_LIBRARIES` for the generated experimental executable.

## Verify actual changes between Git releases

Fetch Git v2.51.1 and v2.52.0 with their tags in a local clone. This replay generates the two raw tar archives with a fixed prefix and tar umask, compares the complete manifests with the Rust program, and matches every regular-file digest against the Git objects and export attributes. The detected change paths are compared with `git diff --raw --no-renames`.

```sh
python3 -m benchmarks.files.tar_member_digests.git_revision "$mizume" "$rust" "$git_checkout"
```
