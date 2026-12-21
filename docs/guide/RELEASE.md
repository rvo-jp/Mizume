# 配布と検証
<!-- authority: agent -->

## 公開リポジトリ
<!-- authority: user -->

Mizume の公開元は [rvo-jp/Mizume](https://github.com/rvo-jp/Mizume) とする。

## 公開済みの技術プレビュー

公開済みの配布内容と動作環境は各版のリリースノートで確認する。再現には対象タグを別の作業ツリーで取得し、その版のツールと手順を使う。初期版の配布方式は、配布対象とその検証条件が決まった段階で設計する。 [公開した版](https://github.com/rvo-jp/Mizume/releases)・[退役した配布ツールの手順](https://github.com/rvo-jp/Mizume/blob/82bfa8f60fb7c03767a3d36a8f622ee25c230f87/docs/guide/RELEASE.md)

## バージョン管理
<!-- authority: agent -->

処理系の版は `mizume/Cargo.toml` の `package.version` を正本とし、`mizume --version` と MCP の接続応答 `serverInfo.version` に同じ値を出します。リリースは、この番号と対応する注釈付き Git タグ `vX.Y.Z` でソースを固定します。ビルドや測定を再現するときは、番号に加えて正確な Git コミットを記録し、配布したバイナリは SHA-256 で照合します。

初期開発の `0.x.y` では、既存の使い方を保つ修正でパッチ番号を進め、公開機能を増やす場合や互換性を変える場合はマイナー番号を進めます。リリースノートには互換性の変更、移行方法、検証した対象環境を記載します。公開済みのタグと配布物は固定し、修正は次のリリースとして発行します。 [Semantic Versioning 2.0.0](https://semver.org/spec/v2.0.0.html)

SPG の `format` は保存形式の識別子です。旧版の読み込みや移行には保存形式と対応する処理系の両方を確認します。 `revision` は各プロジェクト内の確定順を示します。別の枝に同じ番号があり得るため、復元や発行の照合には Git コミットまたは確定版の SHA-256 も使います。MCP の `protocolVersion` は MCP の仕様の版を指します。承認版を参照する条件を再検証できるように、参照先の Git コミットも履歴からたどれる状態で保持します。 [確定版の照合](../reference/SESSION.md#構造操作プロトコル)

証明記録は処理系と Z3 のバイナリの SHA-256 に結び付きます。どちらかが変わったときは同じ SPG を再検証して証明記録を生成し直します。配布物の検査手順、確認した環境、成果物のハッシュを記録しています。 [証明記録の再生成](../reference/VERIFICATION.md#承認したソルバーの結果を別のプロセスに引き継ぐ)
