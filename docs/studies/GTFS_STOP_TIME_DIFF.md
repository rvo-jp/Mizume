# 二つの停車時刻表を一走査で比較する
<!-- authority: agent -->

## 問いと判断

Research B で、既存の一入力向けデコーダを再利用し、実際の二版を確認するネイティブCLIにできるかを検証する。対象は MBTA の `stop_times.txt`。二つの入力が `trip_id` と数値の `stop_sequence` で整列済みの場合、現在行から借りたキーの比較で片側または両側を進められる。任意順の入力を扱う場合は事前の並び替えが必要になる。

対照は、既存の `gtfs-stop-times` の射影を各ファイルに実行してから、確定した二つの中間表を読み比べる方式。投影と解析を両方に実装する費用、両ファイルを全件読み書きする費用、失敗時に結果を保持する条件を比較する。入力を並び替える費用は別に扱う。GTFSでは欄内のタブ・CR・LFが禁止されるため、二入力には既存の物理行を使う。引用内改行を扱う一般 CSV の試作は別の用途を待つ。 [GTFSのファイル要件](https://gtfs.org/documentation/schedule/reference/#file-requirements)・[一般CSVの試作](https://github.com/rvo-jp/Mizume/blob/66395f5e/docs/studies/PAIRED_CSV_RECORDS.md)

## 実装と検証

従来の射影モードのCLI入口と保存例のIDを保持し、`--mode compare` を追加した。既定の射影は従来どおり。他方を留めている間は、進んだ側だけを解析する。比較結果の列挙値を一度決め、同じ値から進行と集計を導く。集計の状態は列番号、IDの範囲、停車順、時刻、件数を保持する。IDのバイト列は現在の行と順序検査用の直前の行から借りる。両モードは同じヘッダー、引用、項目の検査を使う。

入口では従来どおり最初の入力を1 GiBに制限し、比較時の二つ目にも同じ上限を加えた。ファイル作用の保持条件を、射影経路では従来の入力読取・宛先書込み、比較経路では二入力の読取りに分けた。さらに入口が比較モードの場合はファイル書込みを許可しない。内容が不正な場合は側とレコード番号を返し、途中の集計は出さない。 読取り専用の二入力に単一入力と同じ `until` を使い、不正を認識した後は入力を進めない。必要な行が揃った後、標準入力の書き手がパイプを開いたままでも診断が返ることを実行した。

MBTAの隣接した版では共通キーを、離れた版では値の変更を確認できた。Pythonの標準CSVパーサと数値変換を使った採点器で、次の4値が一致した。

| 比較した版 | 一致 | 同じキーで値が変化 | 変更前だけ | 変更後だけ |
| --- | ---: | ---: | ---: | ---: |
| 2025-05-21 → 2025-05-22 | 2,760,170 | 0 | 478 | 3,484 |
| 2025-05-21 → 2026-11-20 | 2,023 | 4 | 2,758,621 | 2,333,245 |

保存例は列順変更、引用、停車順2と10、欠落時刻と0秒、重複、逆順、ヘッダー欠落、標準入力、後半の不正な引用を扱う。独立した合成入力では、180,000バイトを超える行を片側に留めたまま他方を複数の読み取り窓にわたって進め、4値を照合した。 [実行手順](../../apps/gtfs-stop-times/README.md#整列済みの二つの表を比較する)・[独立した採点器](../../benchmarks/files/gtfs_calendar/stop_time_diff.py)

## 同じ検査付きの Rust 対照

Rustの対照は、既存の行読み取りと厳密なCSV境界走査を使う。入力上限、必要列、時刻と停車順の変換、重複・逆順の拒否を持つ。6件の比較モードの保存条件を両方式で照合した。macOS arm64で予熱1回の後、順番を交互にして7回実行し、毎回、独立した期待値に4件数を照合した。

| 変更後のMBTA版 | Mizume CPU時間 | Rust CPU時間 |
| --- | ---: | ---: |
| 2025-05-22 | 1.793秒 | 1.505秒 |
| 2026-11-20 | 1.724秒 | 1.378秒 |

二つの入力でMizumeのCPU時間はRustより約19%と25%長かった。読み取りから集計まで中間ファイルを要しない性質は両方式にある。対象工程で構造上の借用、型、作用の保存条件を利用できた。開発の総コストは別の検証を要する。 [測定環境とSHA-256](../measurements/gtfs/stop-time-diff/results.json)・[試行別データ](../measurements/gtfs/stop-time-diff/trials.jsonl)・[Rust対照](https://github.com/rvo-jp/Mizume/blob/543a3e763deed62a999fa5e0dd6d1dd453a7809a/benchmarks/files/projection_rust/src/bin/gtfs-stop-time-diff-rust.rs)

## 再現

固定した [2025-05-21](https://cdn.mbtace.com/archive/20250521.zip)、[2025-05-22](https://cdn.mbtace.com/archive/20250522.zip)、[2026-11-20](https://cdn.mbtace.com/archive/20261120.zip) のアーカイブと、測定環境のJSONにあるSHA-256を使う。アプリを発行し、両入力の `stop_times.txt` の各値からPythonの対照を組み立てる。

```sh
python3 -m benchmarks.files.gtfs_calendar.stop_time_diff \
  --binary target/release/mizume \
  --before "$before_archive" "$before_sha256" \
  --after "$after_archive" "$after_sha256"
```

Rust対照も取る場合は上記の対照コミットから `benchmarks/files/projection_rust/Cargo.toml` の `gtfs-stop-time-diff-rust` を `cargo build --release --locked` でビルドし、`--rust "$control_executable" --rounds 7` を追加する。そのときは他のビルドや試験を同時に走らせない。

Debian 13.7 arm64では公開したコミットから、最低対応版のRust 1.89.0でビルドした。二組の入力のSHA-256と4件数はmacOSと一致し、関連する24件の試験が通った。両OSで23アプリの発行時334条件を再生した。macOSではRustの99件と、Z3を含む独立Pythonの533件を全件実行した。 [ビルドと試験の観測](../measurements/gtfs/stop-time-diff/results.json)

## 公開ZIPから直接比較する試作

既存の比較器の前で両方または片側の `stop_times.txt` を展開する方式と、二つのデコーダを行カーソルへ接続する方式を比べた。直接版は展開済みの一時領域を0バイトにでき、先頭のCSV違反が分かると残りを読まずに打ち切れた。片側だけを一時展開する方式と直接読む方式の経過時間は、固定したMBTAの二組では同程度。直接版を使うための発行経路と失敗診断は試作から先の課題として記録した。 [実測、採否と再現用コード](https://github.com/rvo-jp/Mizume/blob/0512d2337a2a53fa8a9a1590c492655a9b6ac90f/docs/studies/GTFS_ARCHIVE_INPUTS.md)
