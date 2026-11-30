# 大きなファイルの一部分を読む対照と再現
<!-- authority: agent -->

## Parquet

処理系と `parquet-footer` は [実装を固定した版](https://github.com/rvo-jp/Mizume/tree/3b0e19b7ac1e24453c3eed56a1f04752773d3574/apps/parquet-footer) の手順でビルドする。この枝のC++対照は通常ファイルを一度開き、先頭、末尾、内容の範囲を同じFDから読み、検査後に一時ファイル経由で出力を置き換える。

```sh
clang++ -std=c++20 -O2 -Wall -Wextra -Werror \
  benchmarks/files/positioned/parquet_footer.cpp -o "$work/parquet-footer-cpp"
python3 -m venv "$work/arrow"
"$work/arrow/bin/python" -m pip install pyarrow==24.0.0
"$work/arrow/bin/python" -m benchmarks.files.positioned.compare_parquet \
  "$native_parquet_footer" "$work/parquet-footer-cpp" "$work/results.json" \
  "$january" "$february"
```

入力は [NYC TLCの配布ページ](https://www.nyc.gov/site/tlc/about/tlc-trip-record-data.page) の2025年1月・2月の Yellow Taxi Trip Records。両実行ファイルが書き出したメタデータのハッシュを照合し、マジックと長さを加えた最小の入力からArrowが原本と同じメタデータを読むことを確認する。計測では準備1回、本計測15回を交互に実行する。

## PMTiles

作業先を空にして `capture_sparse_pmtiles.py` を実行する。 [Protomapsの地形データ](https://docs.protomaps.com/pmtiles/openlayers#using-with-a-bundler) のETagを固定して、実物の三範囲だけを取得する。得たデータを元の位置に置き、対象以外の領域が穴になった部分再現を作る。物理領域はファイルシステムに依存する。このファイルの用途は `9/511/0` の再現に限る。

```sh
repo="$PWD"
(
  cd "$work"
  python3 "$repo/benchmarks/files/positioned/capture_sparse_pmtiles.py" > capture.json
  pmtiles tile terrarium-partial.pmtiles 9 511 0 > expected.png
  cp "$repo/benchmarks/files/positioned/copy_range.component.json" \
    "$repo/stdlib/numeric.spg.json" .
  "$compiler" call range.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"copy_range.component.json"}],"output":"copy-range","receipt":"summary"}'
  ./copy-range terrarium-partial.pmtiles selected.png 30543560756 84915
  "$png_export" selected.png validated.png
  cmp expected.png validated.png
)
```

`pmtiles` は [v1.31.2](https://github.com/protomaps/go-pmtiles/releases/tag/v1.31.2)。`png_export` は同じ処理系から [発行](https://github.com/rvo-jp/Mizume/tree/3b0e19b7ac1e24453c3eed56a1f04752773d3574/apps/png-export) した実行ファイルを使う。位置と長さを引数に渡すため、ここで検査するMizume側の能力は範囲読み取りとPNGの検査。
