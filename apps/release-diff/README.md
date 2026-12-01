# release-diff
<!-- authority: agent -->

承認した二つのソース配布物を照合し、通常ファイルの追加・削除・内容変更・モード変更を一つの報告に書く。入力は版ごとの `SHA256SUMS` とソース添付物。各 `SHA256SUMS` の期待値は、確認した配布記録から用意する。実行時に必要なのはネイティブ実行ファイル、四つの入力と報告先。

技術プレビューv0.9.0のmacOS arm64とGNU/Linux arm64の添付に実行ファイルを同梱した。macOS 26.6.2、Debian 12.15と13.7で検証した。 [取得する](https://github.com/rvo-jp/Mizume/releases/tag/v0.9.0)・[以前の添付物を照合する値](../../docs/RELEASE.md)

```sh
release-diff \
  "$old_sums" "$approved_old_sums_sha256" mizume-0.3.0-source.tar.gz "$old_source_gzip" \
  "$new_sums" "$approved_new_sums_sha256" mizume-0.4.0-source.tar.gz "$new_source_gzip" \
  report.tsv
```

`report.tsv` は入力と別の宛先にする。入力ファイルの名前と内容は処理中に維持する。成功時は、二版の検査、入力の解放、差分計算が終わってから宛先を原子的に置換する。入力や比較が不成立の場合は非ゼロで終了し、既存の報告を維持する。

v0.7.0から、置換直前に四つの入力の実体を照合する。同じファイルを報告先に指定した場合は、シンボリックリンクやハードリンクによる別名も含めて、終了値65と `output_input_alias` を返す。実行中は入力と出力の名前を安定させる。 [入力の保護](../../docs/PROTOCOL.md#入力への上書きを拒否する)

## 報告形式

タブ区切り。先頭は `release-diff` と形式版 `1`。続く `old` と `new` の行にはそれぞれ添付物の名前、承認した一覧のSHA-256、照合した添付物のSHA-256が入る。ハッシュは小文字の16進数で出力する。

変更行は相対パスのバイト順に並ぶ。追加は `A`・パス、削除は `D`・パス、変更は `M`・変更種別・パス。種別は `content`、`mode`、`content+mode`。各名前の `.tar.gz` を除いた接頭辞とスラッシュをtar内のパスから取り除き、残る名前をそのまま照合に使う。ディレクトリやリンクと通常ファイルの間で種別が変わると、通常ファイル側の追加または削除を報告する。メンバーの展開は行わない。

## 入力の範囲

- 一覧は各64 KiB、ソース添付は各8 MiB。期待SHA-256は64桁。名前は英数字と `.`、`_`、`-` からなり、最大255バイト。通常の `sha256sum` のテキスト・バイナリ記号に対応する。
- 承認した一覧は全行を検査し、指定名に対応する一件を選ぶ。v0.8.0から、添付物を最大32 KiBずつ一度読み、SHA-256と私有の一時ファイルに同じバイトを渡す。承認値と一致した一時ファイルを展開しながら走査する。私有の一時ファイルは添付物の圧縮サイズまで。展開バイトは固定長の窓で保持する。
- gzipは単一メンバーで末尾まで展開し、CRC、長さ、圧縮バイトの全消費を確かめる。展開後は64 MiB以下。走査時の累計範囲読取りにも、版ごとに独立した64 MiBの上限がある。
- tarは [Git形式の検査](../tar-manifest/README.md) を共有する。各版8,192メンバー以下。接頭辞を除いた名前に重複がある場合は、通常ファイル以外が関与していても拒否する。報告は5 MiB以下。
- v0.8.0では、添付の圧縮サイズが上限を超えた場合は `invalid_source_tar`、比較用の索引が上限を超えた場合は `archive_index_limit` を標準エラーへ返す。どちらも終了値65で、以前の報告を維持する。

## 発行

発行時には明示的に承認したCアーカイブを用意する。固定した [zlib v1.3.2](https://github.com/madler/zlib/tree/da607da739fa6047df13e66a2af6b8bec7c2a498) と [アダプター](native/archive.c) を静的にリンクする。zlibとアダプターはgzipの検査・展開、前進読取りと解放を担当する。tarの規則、承認値の照合、比較、保存条件はSPGに記録される。KernelはC側の作用を未知として扱う。 [ネイティブ依存の承認](../../docs/PROTOCOL.md#外部アーカイブの版を固定する)

[開発版](../../README.md#開発版の取得とビルド) をビルドする。リポジトリのルートで、固定版を含む zlib のGitリポジトリと空の作業領域を指定して実行する。macOSでアーカイブを作るときはPython 3も使う。Appleのアーカイブ生成後に索引の末尾パディングをゼロで揃えてから、発行に使うSHA-256を計算する。

```sh
work="$(mktemp -d)"
sh tools/build_zlib_archive.sh apps/release-diff/native/archive.c "$zlib_git" "$work/archives"
MIZUME_NATIVE_ARCHIVES="$work/archives" \
  python3 tools/build_application.py release-diff --mizume ./target/release/mizume \
  --directory "$work/application"
```

開発版のアーカイブは、macOSではApple Clang 21.0.0とSDK 26.5、Debian arm64では12.15のClang 16とGNU ar 2.40、Debian amd64ではClang 19.1.7とGNU ar 2.44で生成した。Rosettaでは `arch -x86_64 /bin/sh tools/build_zlib_archive.sh apps/release-diff/native/archive.c "$zlib_git" "$work/archives"` でアーカイブを作り、発行にはx86_64用の処理系を指定する。ビルド結果のSHA-256が承認値と異なる場合、発行は拒否される。発行後はコンパイラとアーカイブの設定を使わずに実行できる。 [承認値の正本](diff.component.json)・[前進読取りと通常版の検証](../../docs/studies/LARGE_RELEASE_ARCHIVES.md#通常と大容量を同じ構造から発行する)

## 承認を分けて大容量版を発行する試作

この研究コミットから、公開v0.10.0の処理系と添付に含まれる固定アーカイブを使う。通常版のSPGを発行し、その大きさの契約を保ったまま、別SPGに九つの構造編集を適用して `release-diff-large` を発行する。通常版を承認元に指定した上限緩和をKernelが拒否することも確認する。通常版と大容量版は同じコンポーネントを使う。 [v0.10.0の取得](https://github.com/rvo-jp/Mizume/releases/tag/v0.10.0)

```sh
package=/absolute/path/to/unpacked-mizume-0.10.0
work=$(mktemp -d)
MIZUME_NATIVE_ARCHIVES="$package/native-archives" \
  python3 -m benchmarks.files.release_profiles "$package/mizume" "$work/variants"
python3 -m benchmarks.files.large_release_diff \
  "$work/variants/release-diff-large" "$work/variants/release-diff" "$cmake_inputs" \
  --git-inputs "$git_inputs" --public-inputs "$mizume_inputs" --limits
```

通常版は圧縮8 MiB、展開64 MiB、8,192メンバーを維持する。大容量版の上限は一版ごとに圧縮32 MiB、展開と累計読取りがそれぞれ128 MiB、32,768メンバー、比較一覧が4 MiBから64バイトを引いた量。報告は5 MiBまで。すべての上限を満たした入力を処理し、私有の一時ファイルには承認済み圧縮バイトを保持する。通常版と同じ入力保護を適用する。macOSとDebian 12のarm64で通常SPGは同一で、各環境で再発行した通常実行ファイルは対応する同梱品とバイト単位で一致した。 [結果と照合値](../../docs/measurements/large-release-archives/current-preview-profiles.json)・[CMake、Gitの入手と承認方法](https://github.com/rvo-jp/Mizume/blob/dcb659f60d9d7073b17c2cb0af6b336807a26931/apps/release-diff/README.md#実データと上限の照合)
