# キー集計の探索費用の再現
<!-- authority: agent -->

macOS arm64で行った探索方式の比較。比較用のCSV射影はこのブランチの置換アプリから作る。現在の `csv-key-count` アプリは別の出力書式を使う。

二分探索版 `d28f2d69` と位置キャッシュ付き `59160f65` のコンパイラを独立に `cargo build --locked --release` で用意する。両方の実行ファイルへの絶対パスを指定して、このチェックアウトから三つの観測器を発行する。

```sh
work="$(mktemp -d)"
mkdir "$work/sorted" "$work/cached" "$work/validation"
python3 -m benchmarks.files.key_count_calibration.projection "$sorted_mizume" "$work/sorted"
python3 -m benchmarks.files.key_count_calibration.projection "$cached_mizume" "$work/cached"
python3 -m benchmarks.files.key_count_calibration.projection "$sorted_mizume" "$work/validation" --validate-only
```

[GTFS手順](../../../docs/studies/GTFS_CALENDAR_INGEST.md#公開ソースから発行と更新を再現する)と同じNode.js、DuckDB、取込側を用意する。固定したMBTAの2版とSHA-256は[照合条件の記録](../../../docs/measurements/gtfs/departure-stream/conditions.json)から取得する。

```sh
python3 -m benchmarks.files.key_count_calibration \
  --sorted-exe "$work/sorted/generated/csv-key-count" \
  --cached-exe "$work/cached/generated/csv-key-count" \
  --validation-exe "$work/validation/generated/csv-key-count" \
  --node "$(command -v node)" --importer "$upstream" \
  --feed "$mbta_archive" "$mbta_sha256" --feed "$revision_archive" "$revision_sha256"
```

Rust対照は `csv` と `HashMap` を使う。各試行でPythonから独立に生成したTSVと全出力を照合する。検証のみの観測器は全行を検査して集計出力を空にする。6回の実行で順序を交互に変え、最初の回を除いた5回から中央値を取る。Rust版とMizume版の字句検査には差がある。
