# 配布と検証
<!-- authority: agent -->

## 公開リポジトリ
<!-- authority: user -->

Mizume の公開元は [rvo-jp/Mizume](https://github.com/rvo-jp/Mizume) とする。

## 技術プレビューの配布範囲
<!-- authority: agent -->

タグで固定したソース、macOS arm64・GNU/Linux arm64向けのバイナリ、構造編集から実行までのデモを GitHub で配布する。バイナリ添付には `mizume`、`gtfs-pathway-audit`、`pmtiles-tile`、`pmtiles-vector-properties`、`release-diff`、`zip-member` と再発行用の承認アーカイブを含める。各版の配布範囲、動的依存、検証環境はリリースノートで示す。 [公開した版](https://github.com/rvo-jp/Mizume/releases)・[従来版の配布・検証記録](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/RELEASE.md)

## 候補の作成

[日常の検査](DEVELOPMENT.md#日常の検査) を通したコミットの完全な ID を指定する。macOS と GNU/Linux の各 arm64 ホストで、対応する承認アーカイブと固定 zlib 版のライセンスを用意して `stage` を実行する。Rust 標準ライブラリの通知には使用したツールチェーンの `rust-docs` が必要。Linux では実行が必要な環境のうち最も古いグループでビルドする。

```sh
cargo xtask release stage "$commit" "$new_stage" \
  --archives "$approved_archives" --zlib-license "$zlib_license"

cargo xtask release bundle "$commit" "$new_output" \
  --macos-arm64 "$mac_stage" --linux-arm64 "$linux_stage"
```

`stage` は Git のスナップショットから処理系をビルドし、CPU・CLI・MCP・旧 SPG・公開デモを検査する。同梱アプリはすべて保存条件を満たしたバイトで保存し、対象コミットとハッシュを記録する。通知には処理系の依存パッケージ、Rust 標準ライブラリ、アプリのネイティブ依存を含める。`bundle` はコミット、対象環境、アプリの保存条件の検証記録、承認アーカイブ、格納する全ファイルのハッシュを照合する。検査に合格した場合に配布物と `SHA256SUMS` を一括で配置する。一方のオプションだけを指定するとその環境の予行用添付を作れる。

公開する候補では `SHA256SUMS` とフォルダを照合し、添付を展開して各対象環境でデモと代表アプリを再実行する。Linux は glibc と C++ の動的依存、macOS は最小 OS を記録する。公開後は保存した候補と公開添付のハッシュを照合する。処理系の版と保存形式の扱いは [バージョン管理](#バージョン管理) に従う。

## バージョン管理
<!-- authority: agent -->

処理系の版は `mizume/Cargo.toml` の `package.version` を正本とし、`mizume --version` と MCP の接続応答 `serverInfo.version` に同じ値を出します。リリースは、この番号と対応する注釈付き Git タグ `vX.Y.Z` でソースを固定します。ビルドや測定を再現するときは、番号に加えて正確な Git コミットを記録し、配布したバイナリは SHA-256 で照合します。

初期開発の `0.x.y` では、既存の使い方を保つ修正でパッチ番号を進め、公開機能を増やす場合や互換性を変える場合はマイナー番号を進めます。リリースノートには互換性の変更、移行方法、検証した対象環境を記載します。公開済みのタグと配布物は固定し、修正は次のリリースとして発行します。 [Semantic Versioning 2.0.0](https://semver.org/spec/v2.0.0.html)

SPG の `format` は保存形式の識別子です。旧版の読み込みや移行には保存形式と対応する処理系の両方を確認します。 `revision` は各プロジェクト内の確定順を示します。別の枝に同じ番号があり得るため、復元や発行の照合には Git コミットまたは確定版の SHA-256 も使います。MCP の `protocolVersion` は MCP の仕様の版を指します。承認版を参照する条件を再検証できるように、参照先の Git コミットも履歴からたどれる状態で保持します。 [確定版の照合](../reference/SESSION.md#構造操作プロトコル)

証明記録は処理系と Z3 のバイナリの SHA-256 に結び付きます。どちらかが変わったときは同じ SPG を再検証して証明記録を生成し直します。配布物の検査手順、確認した環境、成果物のハッシュを記録しています。 [証明記録の再生成](../reference/VERIFICATION.md#承認したソルバーの結果を別のプロセスに引き継ぐ)
