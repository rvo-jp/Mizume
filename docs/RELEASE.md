# 配布と検証
<!-- authority: agent -->

## 公開リポジトリ
<!-- authority: user -->

Mizume の公開元は [rvo-jp/Mizume](https://github.com/rvo-jp/Mizume) とする。

## 技術プレビューの配布範囲
<!-- authority: agent -->

タグで固定したソース、macOS arm64・GNU/Linux arm64向けのバイナリ、構造編集から実行までのデモを GitHub で配布する。バイナリ添付には `mizume`、[対象コミットで配布対象に登録したアプリ](../mizume/Cargo.toml)、再発行用の承認アーカイブを含める。次版の候補には、配布物を照合する `tree-content-audit` を含める。各版の配布範囲、動的依存、検証環境はリリースノートで示す。 [公開した版](https://github.com/rvo-jp/Mizume/releases)・[従来版の配布・検証記録](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/RELEASE.md)

## 展開したファイルを照合する

v0.14の配布候補は、各バイナリ添付に対応する `.tree.tsv` を用意する。承認した配布元の `SHA256SUMS` で添付と一覧を照合してから、空の作業場所で添付を展開する。添付された `tree-content-audit` に、展開先・一覧・一覧の承認済みハッシュを渡すと、一覧にある通常ファイルの内容を照合できる。

```sh
(
  set -eu
  name=mizume-0.14.0-linux-arm64
  archive="$name.tar.gz"
  manifest="$name.tree.tsv"
  # macOSでは対象を macos-arm64 にし、sha256sum を shasum -a 256 に置き換える。
  selected="$(awk -v archive="$archive" -v manifest="$manifest" '
    $2 == archive  { a++; print }
    $2 == manifest { m++; print }
    END { if (a != 1 || m != 1) exit 1 }
  ' SHA256SUMS)"
  printf '%s\n' "$selected" | sha256sum -c
  approved_manifest_sha256="$(awk -v manifest="$manifest" '$2 == manifest {print $1}' SHA256SUMS)"
  tar -xzf "$archive"
  "./$name/tree-content-audit" --profile archive "$name" "$manifest" "$approved_manifest_sha256"
)
```

照合に成功すると、元の添付・一覧のSHA-256、検査済みの件数と総バイト数を含む一行を出力する。 [照合の利用条件](../apps/tree-content-audit/README.md)

## 候補の作成

[日常の検査](DEVELOPMENT.md#日常の検査) を通したコミットの完全な ID を指定する。macOS と GNU/Linux の各 arm64 ホストで、対応する承認アーカイブと固定 zlib 版のライセンスを用意して `stage` を実行する。Rust 標準ライブラリの通知には使用したツールチェーンの `rust-docs` が必要。Linux では実行が必要な環境のうち最も古いグループでビルドする。

```sh
cargo xtask release stage "$commit" "$new_stage" \
  --archives "$approved_archives" --zlib-license "$zlib_license"

cargo xtask release bundle "$commit" "$new_output" \
  --macos-arm64 "$mac_stage" --linux-arm64 "$linux_stage"
```

`stage` は Git のスナップショットから処理系をビルドし、CPU・CLI・MCP・旧 SPG・公開デモを検査する。同梱アプリはすべて保存条件を満たしたバイトで保存し、対象コミットとハッシュを記録する。通知には処理系の依存パッケージ、Rust 標準ライブラリ、アプリのネイティブ依存を含める。`bundle` はコミット、対象環境、アプリの保存条件の検証記録、承認アーカイブ、格納する全ファイルのハッシュを照合する。照合アプリを含む版は、確定したバイナリ添付から照合一覧も生成する。検査に合格した場合に配布物、一覧、`SHA256SUMS` を一括で配置する。一方のオプションだけを指定するとその環境の予行用添付を作れる。

公開する候補では `SHA256SUMS` とフォルダを照合し、添付を展開して各対象環境でデモと代表アプリを再実行する。Linux は glibc と C++ の動的依存、macOS は最小 OS を記録する。公開後は保存した候補と公開添付のハッシュを照合する。処理系の版と保存形式の扱いは [バージョン管理](../README.md#バージョン管理) に従う。
