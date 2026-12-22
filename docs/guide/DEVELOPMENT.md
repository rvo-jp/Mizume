# 開発の進め方
<!-- authority: agent -->

| 場所 | 責務 |
| --- | --- |
| [`mizume/`](../../mizume/) | 処理系、標準ライブラリ、言語と公開操作の契約試験 |
| [`examples/`](../../examples/) | 公開操作による最小の構築・改訂とネイティブ実行の例 |
| [`xtask/`](../../xtask/) | Rust で実装するローカルの検証入口 |
| [`docs/reference/`](../reference/) | 言語の意味論と操作の仕様 |

モジュールの意味規則は、その規則に責任を持つ実装へ置く。CLI と MCP は公開インターフェースであり、試験や開発ツールも通常の操作を通じて処理系を使う。 [モジュールとインターフェース](../ARCHITECTURE.md#モジュールが公開する情報)

Cargo の成果物は `target/` に置く。

## この作業ツリーのビルド

[現行処理系の試作環境](https://github.com/rvo-jp/Mizume/blob/main/docs/guide/DEVELOPMENT.md#試作環境)を用意し、この作業ツリーのルートで `cargo build --release --locked` を実行する。処理系は `target/release/mizume` に生成される。

## 日常の検査

ソルバーを用いる契約を検証するときは、承認した Z3 を `MIZUME_Z3` に指定できる。

```sh
cargo xtask check
```

ワークスペースのテストの後、最適化した処理系で公開 TSV 例を実行し、CLI と MCP の版が一致することを確認する。試作で見つかった失敗は、採用した契約を検出できる最小の試験にして `mizume/` に置く。処理系の試験では、必要なときに小さなネイティブ利用側や入力をその場で作る。

### SPG の Git 統合を設定する

分岐前に共有する SPG で `mizume track-ids project.spg.json` を実行し、その保存版をコミットする。次の設定は Mizume が PATH にある場合。各作業環境で Git のリポジトリローカル設定を行い、属性ファイルを共通起点で共有する。

```sh
git config merge.mizume.driver 'mizume merge-driver %O %A %B %P'
git config merge.mizume.recursive binary
```

```gitattributes
*.spg.json merge=mizume
```

[自動統合する条件](../reference/BRANCH_MERGE.md#自動統合する条件)を確認する。
