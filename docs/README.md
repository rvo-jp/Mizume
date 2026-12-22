# Mizume の文書
<!-- authority: agent -->

| 知りたいこと | 文書 |
| --- | --- |
| ビルドと最初のデモ | [README](../README.md#再現) |
| 既存エージェントで編集する手順 | [エージェント接続](guide/AGENT_INTEGRATION.md) |
| 言語の意味論と操作の仕様 | [言語と操作の参照](reference/README.md) |
| 処理系の責務と設計上の選択 | [アーキテクチャ](ARCHITECTURE.md) |
| ワークスペースで作業する手順 | [開発手順](guide/DEVELOPMENT.md)・[バージョン管理と配布](guide/RELEASE.md) |
| 研究の目的、原則、目標 | [ビジョン](research/VISION.md) |
| 仮説の評価方法と採用基準 | [評価方針](research/EVALUATION.md) |
| 設計候補と試作で得た知見 | [研究記録](research/RESEARCH.md) |
| 未完了の作業と優先順位 | [TODO](../TODO.md) |

## 固定した研究資料

| 固定版 | 取得できる資料 |
| --- | --- |
| [研究の分離直前の版](https://github.com/rvo-jp/Mizume/tree/archive/pre-ab-separation) | 研究の分離前に使っていた処理系、標準ライブラリ、公開操作の例と契約試験。 |
| [アプリと実験を退役する直前の版](https://github.com/rvo-jp/Mizume/tree/82bfa8f60fb7c03767a3d36a8f622ee25c230f87) | [48アプリ](https://github.com/rvo-jp/Mizume/tree/82bfa8f60fb7c03767a3d36a8f622ee25c230f87/apps)、[研究記録](https://github.com/rvo-jp/Mizume/blob/82bfa8f60fb7c03767a3d36a8f622ee25c230f87/docs/research/RESEARCH.md)、[測定と評価](https://github.com/rvo-jp/Mizume/blob/82bfa8f60fb7c03767a3d36a8f622ee25c230f87/docs/research/EVALUATION.md)、同版の `xtask` |
| [比較環境を整理する前の版](https://github.com/rvo-jp/Mizume/tree/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724) | [比較の索引](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/README.md)、[研究事例](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/README.md)、当時の採点器と測定記録 |

再現する場合は元のコミットを別の作業ツリーに取得し、その版の手順と依存を使う。 [現行版の検査](guide/DEVELOPMENT.md#日常の検査)
