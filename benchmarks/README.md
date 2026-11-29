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
python3 -m benchmarks.regression
python3 -m benchmarks.regression --list -k release_preflight
python3 -m benchmarks.regression -k release_preflight
```

回帰試験の起動時に、現在のソースを `cargo build --release --locked` でビルドし、Cargo が報告した実行ファイルを全試験に渡します。`CARGO_TARGET_DIR` も利用できます。`--list` はビルドせずに対象の試験名を表示します。個別の実測やエージェント比較は上の回帰試験に含みません。

公開ファイル CLI の試験と移植性検査は、同じ手順でコンポーネントと宣言済みの標準モジュールを一時ディレクトリに配置し、発行します。出力の判定と境界条件の検査は各アプリの試験にあります。 [共通の準備](files/components.py)

全入力の同値性を扱う試験には Z3 が必要です。実行ファイルを `PATH` に置くか、`MIZUME_Z3` に絶対パスを指定します。Z3 が使えない環境で実行できる試験だけを確認するときは、`--allow-missing-z3` を使います。試験の結果には省略も表示されます。別の処理系を意図して使う場合は、`MIZUME_TEST_BINARY` にその実行ファイルを指定し、`python3 -m unittest` で対象モジュールを直接実行できます。

## 作業ディレクトリ

| 場所 | 内容 |
| --- | --- |
| `target/` | Cargo のビルド出力。通常は `debug/` と `release/`、クロスビルドはターゲット名の下に置かれます。 |
| `.benchmarks/` | 継続研究の Git ワークツリー。再利用する入力や上流のチェックアウトは `.benchmarks/local/` に置く。 |
| 一時ディレクトリ | 一回の試行で使う作業ツリー、SPG、入力、実行ファイル。 |
| [`docs/measurements/`](../docs/measurements/README.md#新規実験の配置) | 報告に紐づく保存済みの観測や検証資料。新規の測定は実験ごとのディレクトリに保存します。 |

単発の比較は `mktemp -d` で作業先を用意し、別の Cargo ビルドを使う場合は、その作業先に `CARGO_TARGET_DIR` を設定します。必要な結果と使用したコミットを記録した時点で、作業ツリーを `git worktree remove` で片付けます。
