# release-diff
<!-- authority: agent -->

承認した二つのソース配布物を照合し、通常ファイルの追加・削除・内容変更・モード変更を一つの報告に書く。入力は版ごとの `SHA256SUMS` とソース添付物。各 `SHA256SUMS` の期待値は、確認した配布記録から用意する。実行時に必要なのはネイティブ実行ファイル、四つの入力と報告先。

この研究枝は、大きい入力を前進読取りで比較するビルドを扱う。入力の保護を含むv0.7.0の処理系を使い、ソースから発行する。試作はmacOS 26.6.2とDebian 13.7のarm64で検証した。 [技術プレビューの取得](https://github.com/rvo-jp/Mizume/releases/tag/v0.7.0)

```sh
release-diff \
  "$old_sums" "$approved_old_sums_sha256" mizume-0.3.0-source.tar.gz "$old_source_gzip" \
  "$new_sums" "$approved_new_sums_sha256" mizume-0.4.0-source.tar.gz "$new_source_gzip" \
  report.tsv
```

`report.tsv` は入力と別の宛先にする。成功時は、二版の検査、入力の解放、差分計算が終わってから宛先を原子的に置換する。入力や比較が不成立の場合は非ゼロで終了し、既存の報告を維持する。

置換直前に四つの入力の実体を照合する。同じファイルを報告先に指定した場合は、シンボリックリンクやハードリンクによる別名も含めて、終了値65と `output_input_alias` を返す。実行中は入力と出力の名前を安定させる。 [入力の保護](../../docs/PROTOCOL.md#入力への上書きを拒否する)

## 報告形式

タブ区切り。先頭は `release-diff` と形式版 `1`。続く `old` と `new` の行にはそれぞれ添付物の名前、承認した一覧のSHA-256、照合した添付物のSHA-256が入る。ハッシュは小文字の16進数で出力する。

変更行は相対パスのバイト順に並ぶ。追加は `A`・パス、削除は `D`・パス、変更は `M`・変更種別・パス。種別は `content`、`mode`、`content+mode`。各名前の `.tar.gz` を除いた接頭辞とスラッシュをtar内のパスから取り除き、残る名前をそのまま照合に使う。ディレクトリやリンクと通常ファイルの間で種別が変わると、通常ファイル側の追加または削除を報告する。メンバーの展開は行わない。

## 入力の範囲

- 承認一覧は各64 KiB、ソース添付は各32 MiBまで。添付は処理中に内容を維持する通常ファイルを指定する。期待SHA-256は64桁。名前は英数字と `.`、`_`、`-` からなり、最大255バイト。通常の `sha256sum` のテキスト・バイナリ記号に対応する。
- 承認一覧の全行を検査し、指定名に対応する一件を選ぶ。添付を一度開き、最大32 KiBずつ読み取る。同じ範囲を私有の一時ファイルとSHA-256に渡す。入力を閉じて承認値を照合した後に、私有ファイルを展開しながらtarを読む。
- gzipは単一メンバーの末尾、CRC、長さと圧縮バイトの全消費を検査する。展開と、走査時の累計範囲読取りは、版ごとにそれぞれ128 MiBまで。私有の一時ファイルは圧縮バイトだけを保持し、版ごとに最大32 MiB。展開には固定長の窓を使い、窓の過去の範囲を破棄する。
- tarは [Git形式の検査](../tar-manifest/README.md) を共有する。各版32,768メンバー以下かつ比較用の一時一覧が4 MiBから64バイトを引いた範囲に収まる必要がある。後者の上限では `archive_index_limit` を返す。接頭辞を除いた名前の重複を拒否する。報告は5 MiB以下。

## 発行

発行時には明示的に承認したCアーカイブを用意する。固定した [zlib v1.3.2](https://github.com/madler/zlib/tree/da607da739fa6047df13e66a2af6b8bec7c2a498) と [アダプター](native/archive.c) を静的にリンクする。zlibとアダプターはgzipの検査・展開、固定長の窓での前進読取りと解放を担当する。tarの規則、承認値の照合、比較、保存条件はSPGに記録される。KernelはC側の作用を未知として扱う。 [ネイティブ依存の承認](../../docs/PROTOCOL.md#外部アーカイブの版を固定する)

リポジトリのルートで、v0.7.0の処理系と、固定版を含むzlibのGitリポジトリの絶対パスを指定して実行する。

```sh
work="$(mktemp -d)"
sh apps/release-diff/native/build-archive.sh "$zlib_git" "$work/archives"
cp apps/release-diff/diff.component.json stdlib/sha256.spg.json stdlib/source_tar.spg.json "$work/"
(
  set -eu
  cd "$work"
  export MIZUME_NATIVE_ARCHIVES="$work/archives"
  "$mizume" call release-diff.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"diff.component.json"}],"output":"release-diff","receipt":"summary"}'
  printf '%s\n' "$work/release-diff"
)
```

アーカイブの承認値はApple Clang 21.0.0のmacOS arm64と、Clang 19.1.7・GNU ar 2.44のDebian arm64に対応する。ビルド結果のSHA-256が承認値と異なる場合、発行は拒否される。発行後はコンパイラとアーカイブの設定を使わずに実行できる。 [承認値の正本](diff.component.json)

## 実データと上限の照合

KitwareのCMake 3.31.8と3.31.9から `cmake-<版>-SHA-256.txt` と `cmake-<版>.tar.gz` を同じディレクトリに取得する。既存のMizume二版を含めて照合する場合は、v0.3.0とv0.4.0から `SHA256SUMS` とソース添付を、それぞれ `v0.3.0/` と `v0.4.0/` に取得する。 [CMake 3.31.8](https://github.com/Kitware/CMake/releases/tag/v3.31.8)・[CMake 3.31.9](https://github.com/Kitware/CMake/releases/tag/v3.31.9)・[Mizumeの配布](https://github.com/rvo-jp/Mizume/releases)

リポジトリのルートで、発行した実行ファイルと技術プレビューに同梱した実行ファイルの両方を渡す。採点器は配布一覧のSHA-256、添付のSHA-256と、tarの各メンバーから求めた差分を照合する。報告先を入力の別名にした場合も、比較した入力を維持することを確認する。

```sh
python3 -m benchmarks.files.large_release_diff \
  "$work/release-diff" "$released_release_diff" "$cmake_inputs" \
  --public-inputs "$mizume_inputs" --limits
```

Rustと実行費用を比べる場合は、固定した対照をビルドし、上のコマンドに `--rust "$comparison_target/release/release-diff-rust"` を加える。対照はtar 0.4.46、SHA-256、flate2のzlib-rsを使い、同じ承認順序・前進読取り・入力上限と報告形式を扱う。Rust対照は標準のファイル解放を使う。Mizumeはクローズの成否も確定条件にする。

```sh
CARGO_TARGET_DIR="$comparison_target" cargo build --release --locked \
  --manifest-path benchmarks/files/large_release_rust/Cargo.toml --bin release-diff-rust
```
