# Select and publish an approved release asset
<!-- authority: agent -->

This research driver derives a component from `apps/sha256-export/export.component.json`. The new wrapper reads a bounded checksum manifest, selects one named attachment, and calls the existing checksum-copy entry. The generated graph and executable live in a temporary directory. The checked-in application remains the source for digest parsing and deferred output.

```text
release-export MANIFEST NAME INPUT OUTPUT
```

Each manifest row contains 64 hexadecimal digits, an ASCII space, a text or binary marker (space or `*`), and an ASCII attachment name of at most 255 bytes. Letters, digits, periods, underscores and hyphens are accepted. A final line without LF is valid. The requested name must occur exactly once. The whole manifest is read before the payload is opened. The manifest path names a regular file and accepts 64 KiB. The payload can be a named file or standard input and accepts 1 GiB. Its path comes from the CLI. The manifest provides the expected digest and must come from a trusted source.

Use the three files from the [v0.3.0 release](https://github.com/rvo-jp/Mizume/releases/tag/v0.3.0), including `SHA256SUMS`. Build the compiler with `cargo build --locked --release`.

```sh
python3 -m benchmarks.files.release_manifest.verify "$compiler" "$download_dir"
```

The replay checks both public files, both payload input paths, existing and absent destinations, an open stdin stream, and the exact byte boundaries of both inputs. On GNU/Linux with `strace`, add `--trace-opens` to compare rejected and accepted runs at the actual file-open calls.
