# release-diff
<!-- authority: agent -->

承認した二つのソース配布物を照合し、通常ファイルの追加・削除・内容変更・モード変更を一つの報告に書く。入力は版ごとの `SHA256SUMS` とソース添付物。各 `SHA256SUMS` の期待値は、確認した配布記録から用意する。実行時に必要なのはネイティブ実行ファイル、四つの入力と報告先。

技術プレビューv0.7.0のmacOS arm64とGNU/Linux arm64の添付に実行ファイルを同梱した。macOS 26.6.2、Debian 12.15と13.7で検証した。 [取得する](https://github.com/rvo-jp/Mizume/releases/tag/v0.7.0)・[以前の添付物を照合する値](../../docs/RELEASE.md)

```sh
release-diff \
  "$old_sums" "$approved_old_sums_sha256" mizume-0.3.0-source.tar.gz "$old_source_gzip" \
  "$new_sums" "$approved_new_sums_sha256" mizume-0.4.0-source.tar.gz "$new_source_gzip" \
  report.tsv
```

`report.tsv` は入力と別の宛先にする。成功時は、二版の検査、入力の解放、差分計算が終わってから宛先を原子的に置換する。入力や比較が不成立の場合は非ゼロで終了し、既存の報告を維持する。

v0.7.0から、置換直前に四つの入力の実体を照合する。同じファイルを報告先に指定した場合は、シンボリックリンクやハードリンクによる別名も含めて、終了値65と `output_input_alias` を返す。実行中は入力と出力の名前を安定させる。 [入力の保護](../../docs/PROTOCOL.md#入力への上書きを拒否する)

## 報告形式

タブ区切り。先頭は `release-diff` と形式版 `1`。続く `old` と `new` の行にはそれぞれ添付物の名前、承認した一覧のSHA-256、照合した添付物のSHA-256が入る。ハッシュは小文字の16進数で出力する。

変更行は相対パスのバイト順に並ぶ。追加は `A`・パス、削除は `D`・パス、変更は `M`・変更種別・パス。種別は `content`、`mode`、`content+mode`。各名前の `.tar.gz` を除いた接頭辞とスラッシュをtar内のパスから取り除き、残る名前をそのまま照合に使う。ディレクトリやリンクと通常ファイルの間で種別が変わると、通常ファイル側の追加または削除を報告する。メンバーの展開は行わない。

## 入力の範囲

- 一覧は各64 KiB、ソース添付は各8 MiB。期待SHA-256は64桁。名前は英数字と `.`、`_`、`-` からなり、最大255バイト。通常の `sha256sum` のテキスト・バイナリ記号に対応する。
- 承認した一覧は全行を検査し、指定名に対応する一件を選ぶ。同じ添付物のバイトをSHA-256で照合してから開く。
- gzipは単一メンバーで末尾まで検査する。展開後は64 MiB以下。走査時の累計範囲読取りにも、版ごとに独立した64 MiBの上限がある。
- tarは [Git形式の検査](../tar-manifest/README.md) を共有する。各版8,192メンバー以下。接頭辞を除いた名前に重複がある場合は、通常ファイル以外が関与していても拒否する。報告は5 MiB以下。

## 発行

発行時には明示的に承認したCアーカイブを用意する。固定した [zlib v1.3.2](https://github.com/madler/zlib/tree/da607da739fa6047df13e66a2af6b8bec7c2a498) と [アダプター](native/archive.c) を静的にリンクする。zlibとアダプターはgzipの検査・展開、私有の一時領域の読取りと解放を担当する。tarの規則、承認値の照合、比較、保存条件はSPGに記録される。KernelはC側の作用を未知として扱う。 [ネイティブ依存の承認](../../docs/PROTOCOL.md#外部アーカイブの版を固定する)

[開発版](../../README.md#開発版の取得とビルド) をビルドする。リポジトリのルートで、固定版を含む zlib のGitリポジトリと空の作業領域を指定して実行する。macOSでアーカイブを作るときはPython 3も使う。Appleのアーカイブ生成後に索引の末尾パディングをゼロで揃えてから、発行に使うSHA-256を計算する。

```sh
repo="$PWD"
work="$(mktemp -d)"
sh apps/release-diff/native/build-archive.sh "$zlib_git" "$work/archives"
cp apps/release-diff/diff.component.json stdlib/sha256.spg.json stdlib/source_tar.spg.json "$work/"
(
  set -eu
  cd "$work"
  export MIZUME_NATIVE_ARCHIVES="$work/archives"
  "$repo/target/release/mizume" call release-diff.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"diff.component.json"}],"output":"release-diff","receipt":"summary"}'
  printf '%s\n' "$work/release-diff"
)
```

アーカイブの承認値はターゲットごとに記録する。検証した環境は Apple Clang 21.0.0 での macOS arm64 および x86_64（Rosetta）、Clang 19.1.7・GNU ar 2.44 での Debian 13.7 arm64とDebian 13.8 x86_64。GNU/Linux x86_64はQEMUユーザーモードでソースから発行して実行した。Rosettaでは `arch -x86_64 /bin/sh apps/release-diff/native/build-archive.sh "$zlib_git" "$work/archives"` でアーカイブを作り、発行にはx86_64用にビルドした処理系を指定する。ビルド結果のSHA-256が承認値と異なる場合、発行は拒否される。発行後はコンパイラとアーカイブの設定を使わずに実行できる。 [承認値の正本](diff.component.json)・[GNU/Linux x86_64の発行記録](../../docs/measurements/binary-layout/sha256-native-emission/release-diff-linux-x86_64.json)
