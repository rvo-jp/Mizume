# GEOS のオフセット曲線を使う側の契約
<!-- authority: unknown -->

GEOS の `GEOSOffsetCurve` と `GEOSOffsetCurve_r` は 3.10.3、3.11.1、3.12.0、3.13.1、3.14.0 で同じ C 宣言を持つ。負方向の直線の向き、成分の欠落、距離ゼロ、分割数を別々に観測した。QGIS は地物編集・描画とラベル配置で曲線を使い、PostGIS の `ST_OffsetCurve` は SQL から結果を返す。二つの用途から、利用側ごとの保持条件が依存の更新をまたいで必要になるかを調べた。 [GEOS 3.11.0 の変更](https://libgeos.org/posts/2022-07-01-geos-3-11-0-released/)・[3.12.0 の変更](https://libgeos.org/posts/2023-06-27-geos-3-12-released/)・[PostGIS の仕様](https://www.postgis.net/docs/manual-dev/en/ST_OffsetCurve.html)

## C の公開入口で観測した変化

macOS arm64 で、ハッシュを照合した五つの配布物の GEOS C ライブラリを版ごとに別プロセスで呼んだ。GEOS 自身が返す版を確認し、WKT の直列化方式に左右されないよう各成分の座標を C API で取得した。点列は小数点以下9桁に丸めた。自己交差線は QGIS 利用者が報告した入力を使った。ほかは対照用の小さな入力。 [QGIS の入力と報告](https://github.com/qgis/QGIS/issues/51583)・[GEOS 側の報告](https://github.com/libgeos/geos/issues/816)・[五版の観測](../measurements/geos/offset-history/results.jsonl)

| 観測 | 3.10.3 | 3.11.1 | 3.12.0 | 3.13.1 と 3.14.0 |
| --- | --- | --- | --- | --- |
| 負距離の直線の向き | 入力の逆 | 入力と同じ | 入力と同じ | 入力と同じ |
| 折れ線を距離ゼロで移動 | 元の3点 | 空の線 | 元の3点 | 元の3点 |
| 自己交差線、正距離の成分ごとの点数 | 25、3 | 3 | 3、25 | 3、25 |
| 自己交差線、負距離の成分数 | 2 | 1 | 2 | 2 |
| 鋭角の丸い結合、分割数 4 と 8 の点列 | 異なる | 異なる | 同じ | 同じ |
| 正方形の面、マイター結合の出力 | NULL | 37点 | 37点 | 5点 |

自己交差線の丸い結合では、向きと成分順を取り除くと、3.10.3 と 3.12.0 の各点列が一致した。3.11.1 の欠落はこの正規化で解消できなかった。QGIS のラベル配置に合わせてマイター結合を指定すると、正距離で最長の成分は 3.10.3 の約25.038 から 3.11.1 の約11.211 に縮み、3.12.0 で約25.107 になった。ここでの距離は入力座標と同じ単位。後続候補の判定では、成分を保持する条件と座標の完全一致を区別する必要がある。

## 利用側が既に実装している条件

- QGIS 3.28.2 と 3.34.0 のラベル配置は多成分の最長部分を取り、GEOS 3.11 より前では負距離の線の向きを反転して入力に揃える。3.34.0 の一般のオフセットは分割数の下限を8とする。描画側は線をマイター結合で処理し、面では別のバッファ処理を使う。この試験の鋭角入力では、マイター結合の分割数 0 と 8 の点列は各版で一致した。実際の分割数修正の不具合は再現範囲に含まれない。 [ラベル配置](https://github.com/qgis/QGIS/blob/final-3_34_0/src/core/pal/pointset.cpp#L545-L601)・[分割数の修正](https://github.com/qgis/QGIS/commit/41d6264d63e03190facc078e80710470a3939503)・[描画処理](https://github.com/qgis/QGIS/blob/final-3_34_0/src/core/symbology/qgssymbollayerutils.cpp#L1152-L1180)
- PostGIS 3.5.0 の SQL 入口は距離ゼロなら入力をそのまま返す。通常の線では向きを補正せず GEOS の結果を返し、既存の回帰試験は `ST_Normalize` で向きの差を吸収している。面はオフセット曲線の利用範囲外。 [SQL 入口](https://github.com/postgis/postgis/blob/3.5.0/postgis/lwgeom_geos.c#L1296-L1315)・[C の呼び出しと入力の範囲](https://github.com/postgis/postgis/blob/3.5.0/liblwgeom/lwgeom_geos.c#L1265-L1370)・[回帰試験](https://github.com/postgis/postgis/blob/3.5.0/regress/core/offsetcurve.sql)

利用側の動作についてはタグ固定のソースを確認した。QGIS の画面や PostgreSQL 内の実行は測定範囲外。向きと距離ゼロは既存の短い規則で制御できる。欠落した成分には利用者からの具体的な報告があり、向きの修復と違って局所的な並べ替えでは復元できない。面の結果の変化は C で観測できたが、調べた二つの利用側の線の契約には使われない。三つの後続リリースを同一契約で修復・発行する評価対象としては、必要な変更列がまだそろっていない。 [実案件の採用条件](../benchmarks/API_MIGRATION.md#一度承認した契約を複数の工程で使う)

現行の Mizume の C ABI で扱う引数型には、この入口が使う `double` が含まれない。このケースを対象にする場合は、依存を呼び出す適合層の導入と変更にかかる費用も比較に含める。 [現行の C ABI 型](../../src/model.rs#L172)

## 再現

各版の C 共有ライブラリと対応する GEOS 本体を同じディレクトリに展開し、一版ずつ実行する。Shapely の Python コードは読み込まない。 [測定コード](../../benchmarks/compatibility/geos_offsets.py)

```sh
python3 -m benchmarks.compatibility.geos_offsets /path/to/libgeos_c.dylib
```

| GEOS | macOS arm64 の配布物 | 配布物の SHA-256 |
| --- | --- | --- |
| 3.10.3 | [Shapely 1.8.5.post1](https://pypi.org/project/Shapely/1.8.5.post1/#files) CPython 3.11 wheel | `ab38f7b5196ace05725e407cb8cab9ff66edb8e6f7bb36a398e8f73f52a7aaa2` |
| 3.11.1 | [Shapely 2.0.1](https://pypi.org/project/Shapely/2.0.1/#files) CPython 3.11 wheel | `f470a130d6ddb05b810fc1776d918659407f8d025b7f56d2742a596b6dffa6c7` |
| 3.12.0 | [conda-forge](https://anaconda.org/conda-forge/geos/files) `geos-3.12.0-h13dd4ca_0.conda` | `8c21acd399d7509f6a7c7b65d5415e9500333a043f44dee063942d724adffc4a` |
| 3.13.1 | [Shapely 2.1.2](https://pypi.org/project/Shapely/2.1.2/#files) CPython 3.11 wheel | `16a9c722ba774cf50b5d4541242b4cce05aafd44a015290c82ba8a16931ff63d` |
| 3.14.0 | [conda-forge](https://anaconda.org/conda-forge/geos/files) `geos-3.14.0-h4bcf65f_0.conda` | `3c02ea441210774dd2b3629eb25ba1b016a288d22af3b8f0a934a3a1afa5e609` |
