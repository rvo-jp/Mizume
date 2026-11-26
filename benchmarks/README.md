# ベンチマークと研究用コード

[評価方針](../docs/EVALUATION.md) と [文書一覧](../docs/README.md#評価方針と比較ベンチマーク) から報告を選ぶと、前提条件と再現手順を確認できます。各テーマの実行・採点・回帰テストは同じディレクトリにあります。

| 場所 | 内容 |
| --- | --- |
| [agents/](agents/) | エージェント接続、共通の実行・計測処理 |
| [migration/](migration/) | API 移行、構造編集、分岐の統合 |
| [recovery/](recovery/) | 履歴と保存例を使った回帰修復 |
| [review/](review/) | 変更レビュー、証跡、増分検証 |
| [native/](native/) | ネイティブ実行、C ABI、実行期限 |
| [files/](files/) | TSV、頻度表などのファイル処理 CLI |
| [compatibility/](compatibility/)、[qoi/](qoi/)、[xxhash/](xxhash/) | 互換性、ライブラリと公開 API の保守 |
| [provenance/](provenance/)、[stateful/](stateful/)、[unicode/](unicode/) | 変更の来歴、状態の移行、Unicode の版更新 |
| [fixtures/](fixtures/) | 採点や再現に使用する固定入力と対照実装 |

リポジトリのルートから、たとえば `python3 -m benchmarks.migration.migration_report --help` で実行方法を確認できます。個別の研究ではリンク先の手順に従ってください。比較を開始せずに回帰テストを実行するには、[必要なツール](../README.md#再現) と Python 3 を用意します。

```sh
cargo build --release --locked
python3 -m unittest discover -s benchmarks -t . -p 'test_*.py'
```

全入力の同値性を扱うテストには Z3 を使います。実行ファイルを `PATH` に置くか、`MIZUME_Z3` に絶対パスを指定します。

研究用の Git ワークツリーと再利用するローカル入力は `.benchmarks/` に置きます。Cargo の生成物は `target/` に出力されます。`cargo clean` 後も研究を続けるために必要な作業ツリーは `.benchmarks/` 側で管理します。保存済みの観測結果は [計測データ](../docs/measurements/) にあります。
