# 公開ソースtarの一覧を照合する
<!-- authority: agent -->

比較するのは、実際のv0.3.0添付ソースから得たパス・種別・モード・サイズとGitのコミット情報。Pythonの `tarfile` が全行の期待値を作り、libarchiveの `bsdtar` で同じ順のパスを照合し、Gitで通常ファイルの集合と実行ビットを確かめる。Rust対照は `tar` 0.4.46のシーク付き走査で、同じ入力・累計読取りと出力の上限を使う。実行のたびに一覧の全バイトを照合する。 [公開添付物](https://github.com/rvo-jp/Mizume/releases/tag/v0.3.0)・[Rustの読取り入口](https://docs.rs/tar/0.4.46/tar/struct.Archive.html#method.entries_with_seek)

タブ区切りの一覧、成功時の置換、対象とするUSTARとPAXの範囲は [アプリの仕様](../../../apps/tar-manifest/README.md) に従う。Rust対照にも同じ製品条件を与える。失敗時の標準エラーと終了値の文言は、各方式の実装に従う。計時は正常な非圧縮tarを開いてから一覧が置かれるまでで、gzipの解凍とビルドを含まない。

```sh
cargo build --release --locked
cargo build --release --locked --manifest-path benchmarks/files/tar_manifest/rust/Cargo.toml
(cd "$downloads" && shasum -a 256 -c SHA256SUMS)
gzip -dc "$downloads/mizume-0.3.0-source.tar.gz" > "$work/source.tar"
python3 -m benchmarks.files.tar_manifest.replay \
  target/release/mizume "$work/source.tar" \
  --rust benchmarks/files/tar_manifest/rust/target/release/tar-manifest-rust
```

`$downloads` は添付物と `SHA256SUMS` の置き場所。`$work` は試験用ディレクトリ。macOSでパスの読取り量も確認するには、添付の `pread_meter.c` をClangで動的ライブラリにし、発行した `tar-manifest` の起動時に `DYLD_INSERT_LIBRARIES` へ絶対パスを指定する。

最初のコンポーネントを作る構造操作も、試験用ディレクトリへ再生できる。現行の正本は [コンポーネント](../../../apps/tar-manifest/manifest.component.json)。

```sh
python3 -m benchmarks.files.tar_manifest.construction target/release/mizume "$work"
```
