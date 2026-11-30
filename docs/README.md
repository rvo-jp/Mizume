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
| リポジトリの配置、ブランチ運用、研究結果の保存 | [開発の進め方](DEVELOPMENT.md) |
| SPG を並行編集した枝の統合と競合への対処 | [Git の枝の統合](BRANCH_MERGE.md) |

## 評価方針と比較ベンチマーク

- [評価方針](EVALUATION.md) に、対照方式、指標、反復比較の開始条件があります。
- [比較報告の索引](benchmarks/README.md) から、課題仕様、測定結果、再現手順を参照できます。
- [再現コード](../benchmarks/README.md) と [保存した測定データ](measurements/README.md) を、各報告に対応付けています。

## 先行技術と個別の研究事例

- [先行技術と設計判断](RESEARCH.md) に、論文や既存ツールと Mizume の設計との対応があります。
- [研究事例の索引](studies/README.md) から、実験の仮説、対照、観測、実装に反映した判断を参照できます。
- [TODO](../TODO.md) は、設計や実証で残っている作業の正本です。

## リポジトリの配置

[リポジトリの配置と作業ディレクトリ](DEVELOPMENT.md#リポジトリの配置) を参照してください。
