# ベンチマークと研究用コード

前提条件と再現コマンドは [比較報告](../docs/benchmarks/README.md) と [研究事例](../docs/studies/README.md) にあります。共通の指標と対照方式は [評価方針](../docs/EVALUATION.md) を参照してください。

| ディレクトリ | 内容 |
| --- | --- |
| [support.py](support.py) | 共通の SPG 構築、MCP 通信、子プロセス、再現用 Git、ネイティブ試験の部品 |
| [agents/](agents/) | エージェント接続と費用の計測 |
| [migration/](migration/) | API 移行、構造編集、分岐の統合 |
| [recovery/](recovery/) | 履歴と保存例を使った回帰修復 |
| [review/](review/) | 変更レビュー、証跡、増分検証 |
| [native/](native/) | ネイティブ実行、C ABI、実行期限 |
| [files/](files/) | TSV や頻度表などの CLI、ファイル作用と入出力上限の検証 |
| [file_folds/](file_folds/) | 畳み込みの構築、参照表と並列結合の導出、C++・Rust の対照 |
| [compatibility/](compatibility/) | ライブラリと公開 API の互換性。対象ごとの実行コードと、そのコードが使う C/C++・Rust の対照実装を置く |
| [compatibility/sqlite/](compatibility/sqlite/README.md) | SQLite の実験、言語別の対照、検証用のソース |
| [provenance/](provenance/)、[stateful/](stateful/)、[unicode/](unicode/) | 変更の来歴、状態の移行、Unicode の版更新 |
| [bootstrap/](bootstrap/) | 検証器を Mizume で構築する実験 |
| [fixtures/](fixtures/) | 採点や再現に使用する固定入力と対照実装 |

## 実行

たとえば QOI の再現コードは `benchmarks/compatibility/qoi/`、対応する保存済みの測定は `docs/measurements/qoi/` にあります。複数の対象に共通する検査は `compatibility/` から探せます。

リポジトリのルートから、たとえば `python3 -m benchmarks.migration.migration_report --help` で実行方法を確認できます。個別の研究ではリンク先の手順に従ってください。比較を開始せずに回帰テストを実行するには、[必要なツール](../README.md#再現) と Python 3 を用意します。

```sh
cargo build --release --locked
python3 -m unittest discover -s benchmarks -t . -p 'test_*.py'
```

全入力の同値性を扱うテストには Z3 を使います。実行ファイルを `PATH` に置くか、`MIZUME_Z3` に絶対パスを指定します。

## 作業ディレクトリ

| 場所 | 内容 |
| --- | --- |
| `target/` | Cargo のビルド出力。通常は `debug/` と `release/`、クロスビルドはターゲット名の下に置かれます。 |
| `.benchmarks/` | 研究用の Git ワークツリーと再利用するローカル入力。 |
| 一時ディレクトリ | 一回の試行で使う SPG、入力、実行ファイル。 |
| [`docs/measurements/`](../docs/measurements/README.md#新規実験の配置) | 報告に紐づく保存済みの観測や検証資料。新規の測定は実験ごとのディレクトリに保存します。 |
