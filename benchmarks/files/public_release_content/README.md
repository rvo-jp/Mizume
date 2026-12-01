# Verify and compare two downloaded Mizume releases
<!-- authority: agent -->

The replay uses two published source attachments. Get the three assets from [v0.3.0](https://github.com/rvo-jp/Mizume/releases/tag/v0.3.0) and [v0.4.0](https://github.com/rvo-jp/Mizume/releases/tag/v0.4.0) into separate directories. The replay pins the approved checksum manifests. Each side copies at most the manifest limit to private storage and checks the exact bytes that the selector will read. Production use would need a trusted value for each manifest independently of the files being checked.

From this checkout, build the independent Rust reader with `cargo build --locked --release --manifest-path benchmarks/files/tar_member_digests/rust/Cargo.toml`. Pass the unpacked v0.4.0 compiler on macOS arm64 or build that source tag on another supported target. The `repository` argument must have the two public Git tags.

```sh
python3 -m benchmarks.files.public_release_content.verify \
  "$mizume" "$rust_tar_digests" "$repository" "$v03_assets" "$v04_assets"
```

The construction driver makes two executables from the published `sha256-export` and `tar-manifest` components. The first selects and verifies an attachment, and the second produces the per-file digest list from an uncompressed tar. Python's gzip implementation reads each approved file up to a stated limit and validates the gzip trailer before indexing. The script stages the proposed difference on the output filesystem and then replaces the report after both sides succeed. Both positive and rejection paths use this entry point. The script removes its temporary files and prints the evidence, including the exact report hash and path counts. It does not install the archive members.

The two readers, Git's tagged blobs and `git diff --raw --no-renames` provide independent checks. Git tracks the executable bit, so the reference normalizes archive umask bits only for the Git comparison. Both archive readers compare full numeric modes. The replay injects a wrong attachment, a nonmatching manifest, approved but truncated gzip, an expanded archive over its limit and a duplicate tar path as the second input. Each must keep the prior comparison. The single-run research driver still orchestrates the stages in Python, uses a fixed pair of release names and requires Git for independent scoring.
