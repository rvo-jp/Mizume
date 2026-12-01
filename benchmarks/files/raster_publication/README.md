# Sentinel-2 の範囲取得と検査付き配置
<!-- authority: agent -->

選択した二時点の COG から B04、B08 と SCL を取得し、Mizume で組み立てた共有ライブラリで画素を分類する。配置される GeoTIFF は、別のデコーダーで作った期待値に対して全画素、座標系、原点と画素間隔、NoData を検査する。対象の範囲、分類規則、到達点は [研究報告](https://github.com/rvo-jp/Mizume/blob/main/docs/studies/RASTER_PUBLICATION.md) に記す。

## 入力の承認と出力の検証

Python 3.13.5、Rasterio 1.5.2（GDAL 3.12.2）、NumPy 2.5.5、tifffile 2026.11.26、imagecodecs 2026.11.11、Clang とビルド済みの Mizume を使う。下の手順は macOS の共有ライブラリ名を使う。Linux では `libmask.dylib` を `libmask.so` に替える。記録版を比較する場合は [研究報告](https://github.com/rvo-jp/Mizume/blob/main/docs/studies/RASTER_PUBLICATION.md) の処理系のコミットを使う。

```sh
python3 -m venv .benchmarks/raster-python
. .benchmarks/raster-python/bin/activate
python -m pip install rasterio==1.5.2 numpy==2.5.5 tifffile==2026.11.26 imagecodecs==2026.11.11

mkdir -p .benchmarks/raster-replay/data
root="$PWD/.benchmarks/raster-replay"
compiler=/absolute/path/to/mizume
python -m benchmarks.files.raster_publication.build_mask "$compiler" "$root/base" > "$root/library.json"
library="$root/base/libmask.dylib"
sha=$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["artifact"]["sha256"])' "$root/library.json")

for scene in S2B_10SFH_20250712_0_L2A S2A_10SFH_20250709_1_L2A; do
    input="$root/data/$scene"
    mkdir "$input"
    curl --fail --silent --show-error \
        "https://earth-search.aws.element84.com/v1/collections/sentinel-2-l2a/items/$scene" \
        -o "$input/item-api.json"
    python -m benchmarks.files.raster_publication.publish plan \
        "$input/item-api.json" "$scene" 1000 3000 512 384 \
        --snapshot "$input/ranges" > "$input/approved.json"
    python -m benchmarks.files.raster_publication.publish publish \
        "$input/item-api.json" "$input/approved.json" "$library" "$sha" \
        "$input/approved-mask.tif" --snapshot "$input/ranges" > "$input/receipt.json"
done
python -m benchmarks.files.raster_publication.check "$compiler" "$root/data" > "$root/controls.json"
```

`plan` は公開元の ETag とオブジェクト長を照合し、承認した範囲、画素、分類結果の SHA-256 を記録する。既存の承認と照合するときは、新しい計画で上書きする前に元の記録と比較する。HTTP 応答や元データが変わった場合は、記録した ETag と内容の条件を維持する。 `publish --snapshot` と `check` は保存した範囲だけを使う。範囲の欠落・改変は拒否する。 `check` は二つの時点の配置を入れ替え、故障を入れるたびに旧 GeoTIFF が保持されたことを確認する。さらに、片方のバンドの欠損判定を緩める構造編集を、元の保存例と独立した画素による発行検査で対照する。

## 画素処理の比較

同じ C ABI の対照を Clang の `-O2` でビルドする。自動ベクトル化を切った対照も残す。測定にはメモリに読み込んだ同じ画素と出力バッファを使う。各試行後に全画素の SHA-256 を承認と照合する。

```sh
clang++ -std=c++17 -O2 -shared -fPIC \
    benchmarks/files/raster_publication/reference.cpp -o "$root/cpp.dylib"
clang++ -std=c++17 -O2 -fno-vectorize -fno-slp-vectorize -shared -fPIC \
    benchmarks/files/raster_publication/reference.cpp -o "$root/cpp-scalar.dylib"
python -m benchmarks.files.raster_publication.time_mask "$root/data" \
    "mizume=$library" "cpp=$root/cpp.dylib" "cpp_scalar=$root/cpp-scalar.dylib" > "$root/timing.json"
```

`view_word` を含む処理系では `build_mask ... --use-view-word` で比較用ライブラリを発行できる。主入力の取得、TIFF の圧縮、座標照合、エージェントの作業時間はこの計測の範囲外。

## ファイルから分類するネイティブ実行ファイル

`build_mask ... --artifact executable` は同じ分類関数を使う `raster-mask` を発行する。引数は、16ビットLEの赤と近赤外、展開済みの8ビットSCL、出力するマスクの順。SPG は入力ごとの上限、許可するファイル作用、成功時だけの生マスクの置換を保持する。分類器は初期化済みの書込みビューを借り、実行ファイルが出力バッファを所有する。

```sh
python -m benchmarks.files.raster_publication.build_mask \
    "$compiler" "$root/native" --artifact executable > "$root/executable.json"
sha=$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["artifact"]["sha256"])' "$root/executable.json")
python -m benchmarks.files.raster_publication.check \
    "$compiler" "$root/data" --native-executable "$root/native/raster-mask" --native-executable-sha256 "$sha"
python -m benchmarks.files.raster_publication.publish publish \
    "$input/item-api.json" "$input/approved.json" "$root/native/raster-mask" "$sha" \
    "$input/native-mask.tif" --snapshot "$input/ranges" --native-cli
```

`publish --native-cli` は承認された共有ライブラリの代わりに、同じ引数の位置で実行ファイルとそのSHA-256を受け取る。展開された三面を専用の一時領域に保存し、実行後のマスクを同じ画素と格子の条件で独立に照合する。オンライン取得・GeoTIFFの符号化は、この経路でも利用側の処理。

## 承認済みの接頭部からGeoTIFFを組み立てる

`view_word` と `view_copy` を備えた処理系を指定する。準備側が非圧縮・単一ストリップの空画像を作り、格子と末尾の画素領域を独立検査して接頭部を固定する。二つのネイティブ実行ファイルは同じ入力を使い、片方はバイトごとの既存操作、もう一方は一括コピーで接頭部に画素を続ける。毎試行で出力の全バイトと独立に読んだ画素・格子を照合する。

```sh
python -m benchmarks.files.raster_publication.envelope \
    "$compiler" "$root/data" --trials 11 > "$root/envelope.json"
```

短い入力面はネイティブ実行ファイルが拒否する。接頭部の変更は起動前、別の位置を示す接頭部を渡した場合は最終配置前に拒否する。 [実験条件と処理系の版](https://github.com/rvo-jp/Mizume/blob/main/docs/studies/RASTER_PUBLICATION.md)
