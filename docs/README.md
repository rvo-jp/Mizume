# Mizume の文書
<!-- authority: agent -->

| 知りたいこと | 文書 |
| --- | --- |
| ビルドと最初のデモ | [README](../README.md#再現) |
| 既存エージェントで編集する手順 | [エージェント接続](guide/AGENT_INTEGRATION.md) |
| 言語の意味論と操作の仕様 | [言語と操作の参照](reference/) |
| 処理系の責務と設計上の選択 | [アーキテクチャ](ARCHITECTURE.md) |
| ワークスペースで作業する手順 | [開発手順](guide/DEVELOPMENT.md)・[バージョン管理と配布](guide/RELEASE.md) |
| 研究の目標、採用基準、実験の根拠 | [ビジョン](research/VISION.md)・[評価方針](research/EVALUATION.md)・[先行技術と設計判断](research/RESEARCH.md) |
| 現在の優先順位と作業 | [TODO](../TODO.md) |

## 固定した研究資料

整理前の比較コード、実験手順、生データと監査記録はコミット `f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724` にある。再現する場合は元のコミットを別の作業ツリーに取得し、その版の手順と依存を使う。現行の動作を検査する入口は `cargo xtask check`。 [比較の索引](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/README.md)・[研究事例](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/README.md)・[測定](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/README.md)・[当時の検証コード](https://github.com/rvo-jp/Mizume/tree/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks)

GTFSの全路線集計と停留所名の結合には、MBTAの固定入力とRustの比較対象を使う。 [再現手順と対照コード](https://github.com/rvo-jp/Mizume/tree/3180be0856b01aeb58689c7757ec66af0ab8594d/docs/research/archive/gtfs)
