# Reuse SHA-256 span handling in C and tar consumers
<!-- authority: agent -->

The replay adds one function to a copy of the standard SHA-256 module through the structured edit API. The function updates an existing state for each complete 64-byte block. A remaining short block finalizes the digest. An empty view preserves the state. A consumer that continues reading supplies whole blocks until its final span.

`update_module` is applied to previously published file and C components. The original requirements and IDs are checked, along with the bytes of each rebuilt executable and archive. A fresh C component uses the new helper and links the same C++ client to the generated header. Separate cases check empty, final and failed states.

Use a compiler built at `585916bb`. With an additional checkout of the [tar study](https://github.com/rvo-jp/Mizume/tree/ac01eb2818f0633a7977c3b3a07157a1046575c3/benchmarks/files/tar_member_digests), the driver also derives the tar consumer and compares the old and shared-helper manifests.

```sh
python3 -m benchmarks.native.sha256_span.migrate "$compiler" \
  --tar-study "$tar_study" --archive "$git_tar" --archive "$libzip_tar" --archive "$release_tar"
```

The existing applications continue to own their input size limits. A product interface for arbitrary chunk boundaries would need to preserve the incomplete block across calls.
