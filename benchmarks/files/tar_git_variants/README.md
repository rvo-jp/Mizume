# Git source-tar manifest replay
<!-- authority: agent -->

Use the committed application without changing its flags. The replay publishes the previous component from `9c211639`, stores the SPG as a temporary approval, then applies the structural difference and publishes again. Python's tarfile and libarchive provide independent archive observations. Git supplies expected path modes and export attributes, with a separate comparison of each symlink's stored target.

Download the [v0.3.0 source package](https://github.com/rvo-jp/Mizume/releases/tag/v0.3.0) and decompress it. Get the [libzip v1.12.1](https://github.com/nih-at/libzip/tree/8e037534ccd62f444abbe4ce265443ee74bbfeb3) and [Git v2.52.0](https://github.com/git/git/tree/9a2fb147f2c61d0cab52c883e7e26f5b7948e3ed) source trees. From each external checkout use `git -c tar.umask=0002 archive --format=tar --prefix=<prefix> --output=<tar> <commit>`. The two prefixes are `libzip-1.12.1/` and `git-2.52.0/`.

```sh
python3 -m benchmarks.files.tar_git_variants.verify "$mizume" 9c211639 \
  --archive "$mizume_tar" "$mizume_repo" 4b132ca03f1c3c657213a3c504009b3dcb55406e mizume-0.3.0-source/ \
  --archive "$libzip_tar" "$libzip_repo" 8e037534ccd62f444abbe4ce265443ee74bbfeb3 libzip-1.12.1/ \
  --archive "$git_tar" "$git_repo" 9a2fb147f2c61d0cab52c883e7e26f5b7948e3ed git-2.52.0/
```

The replay creates a fourth local archive with `git init --object-format=sha256`. The `revise` module applies the structural changes to a copy of the original component. The adopted application is the component in `apps/tar-manifest/`.
