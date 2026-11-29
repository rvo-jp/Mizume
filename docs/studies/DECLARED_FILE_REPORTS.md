# 観測と入出力の宣言からネイティブレポートを組み立てる

CSV と UTF-8 に共通の構築器で、有限のバイト遷移が発生させる事象から、件数、開始位置、終了位置、受理とエラー位置を導いた。ファイルの読取り・バッファ上限と出力の対応は、元の公開レポートに結び付ける。CSV では先頭行だけを行数・末尾範囲から除く規則も宣言する。 [構築器](../../benchmarks/file_folds/report_definition.py)・[入力形式](../../benchmarks/file_folds/report_recipe.py)

バイト範囲、遷移、事象、結果の対応を JSON で渡す試作では、宣言は CSV が1,866バイト、UTF-8 が2,114バイト。組み立てた構造編集はそれぞれ392件、325件。ケースは CSV が782件、UTF-8 が941件一致した。CSV は提供する字句規則を参照側と共有し、レポートの計算を別に採点した。UTF-8 は CPython のデコーダーから期待値を得た。展開した編集数は構築器が実行する仕事の量であり、エージェントのトークン数は別の実試行で測る。 [両方の構築と採点](../../benchmarks/file_folds/report_definition_cases.py)

## 共通の字句解析器を用意した新規構築の予備試行

各方式に同じ CSV の遷移と終了時の処理を用意する。Rust と C++ は言語ごとの型付き字句解析器を使える。Mizume の試作 MCP 操作は四つの観測項目を受け、同じ字句解析器に走査・集計・出力を組み立てる。実行ファイルは何れも同じ二つのパスを受け取り、128 MiB の上限、エラー時の既存出力の保持、レポートの値を採点する。 [同じ依頼と採点器](../../benchmarks/file_folds/report_agent_study.py)

Codex CLI 0.169.0-alpha.11.1 と `gpt-6.2-sol` で、各方式を一度実行した。三つの成果物とも168入力に合格し、上限超過、入力欠落、引数エラーも確認した。時間上限は140秒。入出力の合計18万トークンを超えた提出は予算内の合格から外す。計時中には別の回帰試験が動いていた。 [三試行](../measurements/csv/prepared-lexer/pilot.jsonl)

| 方式 | 予算内で合格 | 累積入力 | 出力 | 秒 | ツール呼び出し |
| --- | --- | ---: | ---: | ---: | ---: |
| Mizume | 1/1 | 117,157 | 750 | 26.99 | 5 |
| Rust | 1/1 | 152,313 | 1,942 | 51.57 | 6 |
| C++ | 0/1 | 242,695 | 3,698 | 91.10 | 7 |

Mizume の構造操作1回に渡した宣言は354バイトで、Kernel へ401件の構造編集を送った。残り4回のツール呼び出しもモデルの費用に含まれる。固定した字句解析器から成果物を作る課題の予備試行で、他の課題、初回の字句解析器の実装費、運用や改訂、言語全体の優位性は反復・追試で調べる。

```sh
cargo build --release --locked
python3 -m benchmarks.file_folds.report_definition_cases target/release/mizume csv
python3 -m benchmarks.file_folds.report_definition_cases target/release/mizume utf8
python3 -m benchmarks.file_folds.report_agent_study target/release/mizume --repetitions 3
```
