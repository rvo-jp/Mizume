# Mizume の文書

[ビルドとデモ](../README.md#再現) から始められます。[エージェント接続](AGENT_INTEGRATION.md) には Codex CLI と Claude Code の MCP 設定と操作例があります。

## 現行の設計と利用手順

| 知りたいこと | 文書 |
| --- | --- |
| 言語の目的と採用の成功基準 | [ビジョン](VISION.md) |
| エージェント、Kernel、SPG、コード生成の責務 | [アーキテクチャ](ARCHITECTURE.md) |
| 型、Hole、要求、構造編集、永続化 | [SPG と構造編集](DESIGN.md) |
| CLI と MCP の操作、応答、診断 | [構造操作プロトコル](PROTOCOL.md) |
| 処理系の版番号、配布、SPG の版との関係 | [バージョン管理](../README.md#バージョン管理) |
| 配布候補の検査と予行の記録 | [配布と検証](RELEASE.md) |
| SPG ノードの意味とフィールドの調べ方 | [ノードリファレンス](NODES.md) |
| Git の枝を統合する条件と競合への対処 | [Git の枝の統合](BRANCH_MERGE.md) |

## 評価方針と比較ベンチマーク

- [評価方針](EVALUATION.md) に、対照方式、指標、反復比較の開始条件があります。
- [比較報告の索引](benchmarks/README.md) から、課題仕様、測定結果、再現手順を参照できます。
- [再現コード](../benchmarks/README.md) と [保存した測定データ](measurements/README.md) を、各報告に対応付けています。

## 先行技術と個別の研究事例

- [先行技術と設計判断](RESEARCH.md) に、論文や既存ツールと Mizume の設計との対応があります。
- [研究事例の索引](studies/README.md) から、実験の仮説、対照、観測、実装に反映した判断を参照できます。
- [TODO](../TODO.md) は、設計や実証で残っている作業の正本です。

## リポジトリの配置

| ディレクトリ | 内容 |
| --- | --- |
| [`src/`](../src/) | 処理系とネイティブランタイム |
| [`tests/session/`](../tests/session/) | Rust のセッション、MCP、発行などの統合テスト |
| [`examples/`](../examples/README.md) | 構造操作を再生して試すための入力 |
| `apps/` | [区切り形式](../apps/delimited-check/README.md)、[UTF-8](../apps/utf8-check/README.md)、[JSON Lines](../apps/jsonl-check/README.md)の検査、[改行の変換](../apps/lf-copy/README.md)、[JSON Lines の選別](../apps/jsonl-salvage/README.md)と[項目の抽出](../apps/jsonl-get/README.md)、[パターンで行を選ぶ](../apps/line-select/README.md) CLI |
| [`stdlib/`](../stdlib/README.md) | 公開して再利用する Mizume の標準モジュール |
| [`benchmarks/`](../benchmarks/README.md) | 比較、採点、研究ごとの回帰テストの実行コード |
| [`docs/benchmarks/`](benchmarks/README.md) | 比較課題の仕様・測定・再現手順 |
| [`docs/studies/`](studies/README.md) | 個別の仮説、観測、設計上の判断 |
| [`docs/measurements/`](measurements/README.md) | 報告から参照する観測ログと検証資料 |

生成物とローカルの研究用ワークツリーの配置は、[ベンチマークの作業ディレクトリ](../benchmarks/README.md#作業ディレクトリ) を参照してください。
