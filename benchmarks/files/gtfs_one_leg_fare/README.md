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

## 版別の索引を作り、ネイティブの利用側で連続照会する

圧縮済み時刻表を照会のたびに調べると、対象の便を取るまで全行に触れる。一日分の二路線の実便、停車順、区域、規則と媒体別商品を一回読み、版と運行日を持つSQLiteへ収める。新しいDBだけを作り、完了した読み取り用の具体パスを利用側へ渡す。索引には運賃の答えを保存しない。

C++の利用側は同じSQLiteの読み取りトランザクション内で版・運行日を確認し、問い合わせの便と停車順を調べる。規則と価格は同じDBからC ABIへ渡し、Mizumeで区域照合と金額決定を行う。実行時の依存はシステムのSQLiteとC++ライブラリ。索引の入力に使ったZIPやPythonは繰り返しの照会に必要ない。事前に照合したローカルDBを変更されないパスで使う。入力元SHAと運行日の照合は、同じ入力元を名乗る別のDBの内容を検査する仕組みでないため、配布先では索引作成時の `catalog_sha256` も照合する。

```sh
python3 -m benchmarks.files.gtfs_one_leg_fare.kernel "$mizume" "$archive_build" --static
clang++ -std=c++20 -O2 -I"$archive_build" \
  benchmarks/files/gtfs_one_leg_fare/indexed_consumer.cpp "$archive_build/fare.a" \
  -lsqlite3 -o "$client"
python3 -m benchmarks.files.gtfs_one_leg_fare.indexed \
  "$old_mbta" "$old_sha" 2025-05-21 "$catalogs/20250521.sqlite" > "$catalogs/20250521.json"
python3 -m benchmarks.files.gtfs_one_leg_fare.indexed \
  "$new_mbta" "$new_sha" 2026-11-20 "$catalogs/20261120.sqlite" > "$catalogs/20261120.json"
printf 'Boat-F4-0630-Long-B-01-Weekday-Summer-25\tBoat-Long-South\tBoat-Charlestown\n' |
  "$client" "$catalogs/20250521.sqlite" "$old_sha" 20250521
python3 -m benchmarks.files.gtfs_one_leg_fare.check_indexed "$client" "$catalogs" "$archives"
```

各問い合わせは便、乗車停留所、降車停留所をタブと改行で区切る。異なる版・日は開始時に拒否し、逆方向や乗降できない便は `error<TAB>no_leg`。同じC++入口とDBで `--sqlite-control` を指定すると、SQLiteの結合で運賃を求める。採点は両方式を原本の別のSQLite・Decimal計算と照合し、索引を作った後で選んだ区間を確認する。測定には起動・初回の応答と、接続を再利用したパイプ往復を用いる。

## 別発行する部品のバイト配置を固定する

`wire.py` 内の三つのレコードで各欄の名前、幅、順序を定める。SPGの読み書き、Pythonのシリアライズ、C++の補助ヘッダーを同じ宣言から作る。ネイティブの公開名には、その宣言から得たSHA-256の先頭128ビットを含める。利用側は組み立て時に選んだ宣言のシンボルを要求する。C++の静的リンクとPythonの動的検索は、相手が違うシンボルを提供する場合に止まる。

この試作では元の配置と、出発・到着区域の位置だけを変えた配置を比較する。どちらも同じC引数型、同じバイト数、同じ実運賃を持つ。既存のDBはどちらでも使える。宣言の意味の正しさと、呼出し中のメモリの寿命は、独立採点と各バインディングのC契約で確認する。C引数名や関数全体の意味は、この配置の識別子に含めない。

```sh
python3 -m benchmarks.files.gtfs_one_leg_fare.check_wire \
  "$mizume" "$archives" "$catalogs" "$wire_proof"
```

採点は一致する二組の発行と、両方向の混在を再現する。原本にある逆方向の規則を使い、配置の識別を外すと金額と商品が同じまま別のレググループへ変わることも確認する。独立に部品を配る必要がある場合の検証とし、一組の固定ビルドでは同じスナップショットに結び付けたヘッダーとアーカイブの発行で足りる。
