# 実MBTAの一乗車区間の運賃を求める
<!-- authority: agent -->

二つの承認済みMBTAフィードで、Charlestown FerryとFitchburg Lineの現金運賃を確認する。日付、実便、停車順、乗車・降車、路線のネットワーク、停留所の所属区域を原本で確認する。候補の規則、媒体別の商品と十進価格は、まだ結合していない別々の入力としてMizumeに渡す。Mizumeの関数が区域を照合し、商品と現金媒体を結合して、標準の固定小数点変換で整数セントを求める。

対象は単一レグ。指定区域のない一つのFerry規則と、両端の区域が指定された鉄道規則を扱う。鉄道は停留所の所属を複数保持する。対象ネットワークで時刻枠や優先度が必要な行を見つけた場合は拒否する。乗継専用の行はこの照会から除く。現金の商品がない場合と、異なる商品またはレググループが重なる場合は、バイト出力を変更せず別の終了値を返す。 [GTFSの運賃規則](https://gtfs.org/documentation/schedule/reference/#fare_leg_rulestxt)・[MBTAの規則拡張](https://github.com/mbta/gtfs-documentation/blob/master/reference/gtfs.md#fare_leg_rulestxt)

以下の例ではPython 3.11以降と、公開v0.10.1、対応するClangを使う。承認したZIPは上限40 MiBのバイト列として一度取得し、SHA-256を照合した同じバイトから表を展開する。純粋なMizumeライブラリの実行は、便の検索やZIP読取りと分離している。

```sh
python3 -m benchmarks.files.gtfs_one_leg_fare.kernel "$mizume" "$new_directory"
# Linuxでは fare.so を指定する
library="$new_directory/fare.dylib"
python3 -m benchmarks.files.gtfs_one_leg_fare.quote \
  "$library" "$old_mbta" 0080c5e7b934984d11c077e80a7f9e4fd1e69fa26436de70ac9051b3897b94a8 \
  Boat-F4 Boat-F4-0630-Long-B-01-Weekday-Summer-25 Boat-Long-South Boat-Charlestown 2025-05-21
python3 -m benchmarks.files.gtfs_one_leg_fare.check "$library" "$archives"
```

`archives` に `20250521.zip` と `20261120.zip` を置く。取得元と承認値は [MBTAの入力記録](https://github.com/rvo-jp/Mizume/blob/main/docs/measurements/gtfs/fixed-fare-amounts/results.json) にある。比較側は原本の規則、路線、停留所所属、商品をSQLiteで結合し、Pythonの十進型で価格を照合する。同じ商品表を使いながら、規則一行の接続先を別商品に変えた対照も検査する。
