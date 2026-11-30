# PNGの長さ付きチャンクを順に検査する
<!-- authority: agent -->

## 確かめること

STLは先頭以降のレコード幅が固定される。PNGではチャンクごとの先頭にある長さに従ってデータを読み、データの後でCRCを照合する。入力の一部にある長さが次の読み取り境界を変える形式を実データで調べる。CLIの対象はPNGの署名、チャンク長、チャンク名、全チャンクのCRC、主要チャンクの順序・個数と終端。画像データの展開、画像の表示、画素・個別のチャンク内容の妥当性は別工程とする。 [PNG第三版のデータストリーム構造](https://www.w3.org/TR/png-3/#5DataRep)

- 初めに既存のバイト畳み込みを使い、PNGの所定のCRC-32を純粋な処理で計算する。Pythonの `struct` と `zlib.crc32` がチャンク単位で読み取る独立対照とする。
- 署名、長さフィールド、チャンク名、データ、CRCの各位置の切断、CRCの改変、順序の誤り、余分な末尾を区別する。データ長を確保容量に使わず、処理は標準入力でもできることを確かめる。
- 実入力はlibpngの参照用画像群と、約29 MBのNASA公開画像。内容をリポジトリに複製せず、取得元・版・SHA-256を記録する。 [libpngの画像群](https://github.com/pnggroup/libpng/tree/49363adcfaf098748d7a4c8c624ad8c45a8c3a86/contrib/pngsuite)・[NASA、ESA、CSA、STScIによる画像](https://science.nasa.gov/asset/webb/webbs-first-deep-field-nircam-compass-image/)
- 性能の不足が確認できれば、まずCRCの計算とフレーミングの費用を切り分ける。可変長の読み取りを処理系に持たせる候補は、宣言サイズの分だけメモリを確保せず、チャンク境界をまたぐ誤読や切断の扱いを大幅に減らせる場合に検討する。

## 論理的な断片長を固定する試作

`fold_file.block` の固定幅に代えて `"request":{"bytes":42,"fragment_bytes":8192,"complete":43}` を試した。42は入力を直接参照できず、畳み込み状態だけから1〜4,294,967,295の長さを返す純粋な式。43は更新式専用の `bool` 仮引数。新しい領域の最初のバイトが届いたときにだけ要求を一回評価する。指定長まで、最大 `fragment_bytes` ずつ同じ幅で区切り、最後の借用で `complete=true` にする。残りがあるまま正常なEOFに達したときは、未処理の端数を一回だけ `complete=false` で渡す。空の端数は渡さない。物理的な読み取り窓とは別に `fragment_bytes` 分までを確保し、宣言された長さでは確保しない。I/O失敗、上限超過、無効な要求幅は既存の `status` を使う。読み取り予算には実際に先読みしたバイトを含む。

バイト版と比べ、長さ・チャンク名・CRCの途中をためる整数、バイト位置、残余ペイロード数、署名の途中での一致判定の4項目をアプリの状態から除けた。PNGの終端では余分な1バイトを検出した時点で停止する。同じバイト列を2バイトと25バイトの読み取り窓で読み、通常ファイルと標準入力の両方で論理的な区切りと完了ビットが一致することを確認した。空入力や領域直後のEOFでは次の長さを評価せず、無効な幅を要求して次の領域へ進んだ場合は拒否した。

| macOS arm64 Apple M1、CPU中央値 | NASA Webb、29,227,662 B | NASA Exoplanet Scale、18,345,995 B |
| --- | ---: | ---: |
| Mizume、バイトごとの状態遷移 | 161.82 ms | 102.89 ms |
| Mizume、固定8192バイト内で状態遷移 | 162.88 ms | 102.82 ms |
| Mizume、状態から長さを要求 | 164.51 ms | 103.58 ms |
| Rust、同じ1バイトCRC表 | 129.31 ms | 82.53 ms |
| Rust、crc32fast 1.5.0 | 12.16 ms | 9.18 ms |

同じコンパイラで3種類を生成し、同じCRC表と診断を持たせた。23条件を名前付きファイル・標準入力で独立実装に照合した後、ウォームアップ後に実行順を交代して各9回計測した。固定8192バイトの対照はEOFまで入力が届く条件で結果が一致する。短い余分な末尾を送ったままパイプを開いている条件での早期拒否は、バイト版・可変長版の動作である。

可変長版はアプリの状態を14項目から10項目へ、ノード数を662から649へ減らした。実行時間の差はこの比較で利点を確認できる大きさに達しなかった。特に、より速い独立CRCとの比較で約11〜14倍の差が残り、読み取り方式の変更だけでは埋まらない。CRCと読み取り境界の表現を別々に改善できるか調べる。試作した可変長の機能はこの時点では研究ブランチに置く。 [試行の根拠](../measurements/png-chunks/results.json)・[個々の試行](../measurements/png-chunks/trials.jsonl)・[NASA Exoplanet Scale](https://svs.gsfc.nasa.gov/12805/)

## 計算を8バイト単位に変える対照

同じ可変長の読み取りを使い、CRCの更新だけを純粋なMizumeの8バイト単位の表計算に替えた。各1バイト表はIEEE CRC-32の多項式から導き、最大7バイトの末尾は元の更新に戻す。ハードウェア固有の命令や処理系の追加は使わない。同じ23条件を両入力経路で通し、PngSuiteの15枚とWebbの実画像も検証した。

| 同じ読み取り方式での再測定、CPU中央値 | Webb | Exoplanet Scale |
| --- | ---: | ---: |
| 1バイトのCRC更新 | 161.05 ms | 102.38 ms |
| 8バイトのCRC更新 | 36.60 ms | 23.90 ms |
| Rust、crc32fast 1.5.0 | 11.99 ms | 9.05 ms |

CPU時間は約4.3〜4.4倍改善した。処理系による区切り処理の差より大きい。SPGは649から755ノードに増え、既存ライブラリを使うRustに対しては約2.6〜3.1倍のCPU時間が残った。新しい構文を加える前に、既知の純粋な演算を同じSPGから成熟したネイティブ計算へ置き換えられるか調べる。 [8バイト計算の測定](../measurements/png-chunks/slicing-results.json)・[試行](../measurements/png-chunks/slicing-trials.jsonl)

## 再現

libpngの固定版から `contrib/pngsuite` を用意し、測定データに記録したURLの画像とSHA-256を使う。リポジトリのルートでリリースビルドし、`benchmarks/files/projection_rust/Cargo.toml` の `png-chunks-rust` を `--release --locked` でビルドする。

```sh
python3 -m benchmarks.files.png_framing \
  --binary "$mizume" --rust "$png_rust" \
  --byte-revision f3ac3ae8 --span-revision bda2ea70 \
  --input "$webb" 3863cca00b6c080f00a697f98780ceb95a691acea281f3afe31c8df26e723aa5 \
  --input "$exoplanet" 1c905a311a3885229917179cec4f406aad60940a63046981250b6516024b5c43 \
  --rounds 9
```

可変長試作のコミット `bda2ea70` で8バイト計算を含めずに比較する場合は、`--span-revision` を省く。
