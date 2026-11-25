# ベンチマークと研究用コード

[評価方針](../docs/EVALUATION.md) と [文書一覧](../docs/README.md#評価方針と比較ベンチマーク) から対象の報告を選び、その再現手順を参照してください。比較によって必要なツールチェーン、参照版、外部エージェントの認証が異なります。

| 場所 | 内容 |
| --- | --- |
| このディレクトリの Python スクリプト | 採点、比較実行、結果の集計。多くはリポジトリのルートから `python3 benchmarks/<スクリプト名> --help` で引数を確認できます。 |
| [fixtures/](fixtures/) | 採点や再現に使用する固定入力と対照実装 |
| [provenance/](provenance/) | 設定、引数、仕様例と実際の保守変更との関係を検証するコード |
| [stateful/](stateful/) | 状態の移行を扱う検証と対照実装 |
| [unicode/](unicode/) | Unicode 規則の互換性や版更新を検証するコード |

比較を実行せずに採点や操作の回帰テストを確認するには、[必要なツール](../README.md#再現) と Python 3 を用意し、リポジトリのルートで実行します。

```sh
cargo build --release --locked
python3 -m unittest discover -s benchmarks -p 'test_*.py'
```

保存済みの観測結果は [計測データ](../docs/measurements/) を参照してください。
