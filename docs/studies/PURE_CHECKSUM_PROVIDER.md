# 同じSPGのCRC計算を既存のネイティブ実装に替える
<!-- authority: agent -->

[PNGの実験](PNG_CHUNK_AUDIT.md) では、同じチェックサム計算で可変長読み取りに替えても時間はほぼ変わらなかった。Mizumeだけで計算を8バイト単位にするとCPU時間は約4.3〜4.4倍改善し、最適化済みのRustライブラリに対して約2.6〜3.1倍残った。次はパーサ、入出力、検査条件を固定し、借りた範囲のCRCだけを成熟した処理に替えた場合の上限を測る。

## 対照

比較元は固定コミット `bda2ea70` のPNGコンポーネント。処理系で発行した純SPG版と、その発行時のLLVM IRで借用範囲を畳み込む関数一つを置き換えて再リンクした版を使う。発行時の構造と保存条件は同じ。置き換え後の実行ファイルは、試験側が終了値、診断、観測結果を独立に確認する。この研究用の再リンクを、処理系の自動選択やSPGの外部呼び出し機能として提供していない。

zlibの `crc32_z` は32ビットの標準CRCを計算し、公開境界で前処理と後処理の補数を適用する。Mizumeの更新は補数変換前の状態を受け渡すので、接続部が渡す前と受け取った後に変換する。空の範囲では元の状態を返す。ライブラリには読み取り専用の連続範囲とその長さを渡す。 [zlibのチェックサム関数](https://zlib.net/manual.html#Checksum)

型検査済みの借用、保存した検査例、既存のネイティブ処理を組み合わせる構成の実行費用を測る。実用の選択肢には、処理系で元の漸化式との等価性を確認して加速する方式、承認した標準モジュールと固定したネイティブ実装を結ぶ方式、可搬なSPG実装の継続利用がある。GCCにも、特定のCRCループを命令や表へ替える既存の最適化がある。一般化の判断では、他の処理で同じ選択境界が必要か、可搬な実装に戻れるか、対象外の式を誤って認識しないかを確認する。 [GCCのCRC最適化](https://gcc.gnu.org/onlinedocs/gcc-15.2.0/gcc/Optimize-Options.html#index-foptimize-crc)

## 再現

zlibの開発ヘッダーとClangがある環境で、研究ブランチの処理系と `benchmarks/files/projection_rust/Cargo.toml` の `png-chunks-rust` をリリースビルドする。画像の取得元とSHA-256は [PNGの測定](../measurements/png-chunks/results.json) にある。

```sh
python3 -m benchmarks.files.png_crc_provider \
  --binary "$mizume" --rust "$png_rust" \
  --input "$webb" 3863cca00b6c080f00a697f98780ceb95a691acea281f3afe31c8df26e723aa5 \
  --input "$exoplanet" 1c905a311a3885229917179cec4f406aad60940a63046981250b6516024b5c43 \
  --rounds 15
```

`--check-only` では実行時間を測らず、zlibに接続する試験、CLIの対照、入力のハッシュと出力の照合を行う。

## 結果

| macOS arm64、CPU中央値 | Webb 29.2 MB | Exoplanet Scale 18.3 MB |
| --- | ---: | ---: |
| Mizumeの純粋な1バイト更新 | 160.36 ms | 101.60 ms |
| 同じSPGのCRCをzlibに接続 | 8.03 ms | 6.13 ms |
| Rust、crc32fast 1.5.0 | 12.02 ms | 9.15 ms |
| Rust、同じzlib | 7.84 ms | 6.55 ms |

実行順を交替して、入力ごとに15回測った。同じzlibを利用するとMizumeとRustの差は小さく、CRC計算の選択が元の約17〜20倍の差を説明した。処理系を介した高速な計算の再利用が成立するかを評価した結果であり、開発の総コストはこの比較から得られない。

zlibへの接続部では、26種の初期値、全256種の1バイト入力、空、非整列、長さの端数、途中状態からの継続を含む計37,076件を、ビット単位で更新する独立実装と照合した。macOSのzlib 1.2.12とDebianの1.3.1で一致した。2枚の実画像と、23条件の名前付きファイル・標準入力で、CLIの診断と結果も一致した。 [測定と検証](../measurements/png-chunks/provider/results.json)・[個々の試行](../measurements/png-chunks/provider/trials.jsonl)

既存のKernelの等価性検査で、純粋な1ビット計算を8回適用する実装と、CRC表で1バイトを更新する実装が、任意の32ビット状態と任意の入力値の下位8ビットに対して一致することも証明した。CastagnoliのCRC表と、最終要素だけを1ビット変えた表は反例を返して拒否した。証明の対象はSPGの計算。zlib側のC実装にはAPIの契約と上記の観測を適用する。

```sh
MIZUME_Z3="$z3" python3 -m benchmarks.files.png_crc_proof --binary "$mizume"
```
