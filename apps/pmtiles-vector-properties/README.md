# pmtiles-vector-properties
<!-- authority: agent -->

ローカルのPMTilesから座標で一つのベクトルタイルを選び、指定レイヤーの各フィーチャーから一つの属性をJSON Linesに保存する。下の例は公開ZCTAデータのズーム7、列38、行48を使う。SHA-256は選択した圧縮タイルの承認値。利用するデータ版の管理者から入手する。 [公開ZCTAデータ](https://r2-public.protomaps.com/protomaps-sample-datasets/cb_2018_us_zcta510_500k.pmtiles)

```sh
pmtiles-vector-properties zcta.pmtiles report.jsonl 7 38 48 \
  c90cb1467c6ae6298a90c87f7fede591f986b7d9fc607e740651f8c379056734 \
  zcta ZCTA5CE10 string
```

この照会では79行が保存される。最初の行は次のとおり。

```json
{"index":0,"id":null,"property":{"kind":"string","value":"11952"}}
```

`index` はレイヤー内の0始まりの順番。IDがある場合は十進文字列、欠落は `null`。属性の欠落も `null` で表す。整数属性は正確な十進文字列、`float` と `double` はIEEE 754のビット列を16進文字列にする。属性種別には `string`、`bool`、`int`、`uint`、`sint`、`float`、`double`、またはすべての種別を許す `any` を指定する。

## 対応する入力と保存

PMTiles v3の内部索引とMVTタイルがそれぞれgzipで圧縮されたローカルファイルに対応する。座標は0始まりでズーム0〜31。根の索引はファイルの先頭16 KiBに収まる必要がある。訪れた索引は根を含めて最大四つで、圧縮128 KiB、展開512 KiBが一つあたりの上限。タイルは圧縮・展開ともに2 MiB、出力は4 MiB。読み取るデータは合計2,621,567バイト以下。訪れた索引では、選択されない項目の範囲も宣言された区画と照合する。

レイヤーは明示の名前、範囲、有効なバージョン2を持つ必要がある。選択レイヤーの各フィーチャーはpacked属性列を一つまで持てる。検査の対象は、指定した属性と辞書参照。未訪問の索引、形状、他のレイヤーのフィーチャー内容は検査範囲外。 [PMTiles v3仕様](https://github.com/protomaps/PMTiles/blob/main/spec/v3/spec.md)・[MVT 2.1仕様](https://github.com/mapbox/vector-tile-spec/blob/master/2.1/README.md)

入力を閉じてから、圧縮タイルのSHA-256、gzip、属性と出力のUTF-8を検査する。保存先は新しいパスか通常ファイルで、検査を通った報告で一度だけ原子的に置き換える。入力と出力がリンクを含め同じ実体を指す場合は拒否する。読取り中は入力の内容と名前、保存先の親ディレクトリを安定させる。

## ソースから発行

macOS arm64とGNU/Linux arm64向けの承認アーカイブを定義している。展開済みソースのルートで、Python 3.11以降、Mizume v0.10.1以降、ホストのClang、承認アーカイブを用意する。下のコマンドはGit履歴を参照しない。アーカイブは `mizume` に隣接する `native-archives/` か、`MIZUME_NATIVE_ARCHIVES` が指す絶対パスのディレクトリに置く。

```sh
python3 tools/build_application.py pmtiles-vector-properties --mizume "$mizume"
```

gzip展開には [PNG抽出と同じzlibアーカイブ](../pmtiles-tile/README.md#発行) を使う。属性アーカイブを準備する場合は、下記の固定版を使い、`vtzero` と `protozero` にそれぞれのチェックアウトの絶対パスを設定する。macOSはApple Clang 21とSDK 26.5、GNU/LinuxはDebian 12.15のClang 16とGNU ar 2.40で再現した。 [vtzeroの固定コミット](https://github.com/mapbox/vtzero/tree/c86e378d466950337f203e2dd5ee6aa743cabb3c)・[protozeroの固定コミット](https://github.com/mapbox/protozero/tree/f379578a3f7c8162aac0ac31c2696de09a5b5f93)・[同梱する通知](notices/)

```sh
work="$(mktemp -d)"
clang++ -std=c++20 -O2 -Wall -Wextra -Werror -fPIC \
  -ffile-prefix-map="$vtzero"=vtzero -ffile-prefix-map="$protozero"=protozero \
  -I"$vtzero/include" -I"$protozero/include" \
  -c apps/pmtiles-vector-properties/attributes.cpp -o "$work/attributes.o"
# macOS
xcrun libtool -static -D -o "$work/attributes.a" "$work/attributes.o"
# GNU/Linux
ar rcsD "$work/attributes.a" "$work/attributes.o"
shasum -a 256 "$work/attributes.a"
```

実行するOS側のアーカイブ生成コマンドを選ぶ。アーカイブのSHA-256が [コンポーネントの対象別承認値](vector.component.json) と一致したら、`<SHA-256>.a` としてzlibの承認アーカイブと同じ場所に置く。発行前に九つの実行条件と読取り上限を検査する。実行時にはシステムのC++標準ライブラリを使う。C++アダプターはファイルを開かず、渡されたメモリから属性を選ぶ。 [共有する範囲計画](../../stdlib/README.md#pmtilesのベクトルタイル)・[独立した採点](../../docs/studies/POSITIONED_FILE_INPUT.md#ベクトルタイルの辞書から属性を発行する)
