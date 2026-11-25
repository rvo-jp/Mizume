# simdutf の互換 API が返す観測

simdutf v9.0.0 は Base64 の詳細デコード API を追加し、v9.2.0 は容量を制限する UTF 変換にも詳細 API を追加した。引き続き利用できる既存 API と、同じ処理について消費入力・出力・終了理由を返す新 API の両方を検査した。 [v9.0.0](https://github.com/simdutf/simdutf/releases/tag/v9.0.0)・[v9.2.0](https://github.com/simdutf/simdutf/releases/tag/v9.2.0)

## 旧 API と詳細 API の照合

v8.2.0、v9.0.0、v9.1.0、v9.2.0 の公開コミットを macOS arm64 でビルドした。Base64 は ASCII の空白やパディングを含む 18 入力を、異なる末尾処理・アルファベットの 4 設定と 8・16 ビットの入力表現で実行した。UTF-16 は正常な入力と対応しないサロゲートを含む 8 入力を、出力容量 0–12 バイトで実行した。各境界で C++ ヘッダーから利用側を再ビルドし、旧 API の終了情報と返された有効な出力バイト列を比較した。

| API | 各版での旧例 | 版の間で異なった旧例 | 詳細結果から旧結果へ写したときの不一致 |
| --- | ---: | ---: | ---: |
| Base64 | 144 | 0 | 0（v9.0.0 以降の各版） |
| UTF-16 → UTF-8 | 104 | 0 | 0（v9.2.0） |

二つの API は異なる規則で旧結果を返す。Base64 の旧カウントは、成功時は出力バイト数、失敗時は入力位置に対応する。UTF 変換の旧戻り値は、出力容量が足りない場合も書いたバイト数を返し、サロゲートの異常を検出した場合は 0 を返す。詳細 API の同じフィールドを選ぶだけでは両方を表現できない。既存の C++ テストも一部の入力でこの対応を確認しており、v9.2.0 で `base64_tests` と `convert_utf16_to_utf8_safe_tests` をビルドして実行したところ、両方が合格した。 [Base64 の結果型](https://github.com/simdutf/simdutf/blob/v9.0.0/include/simdutf/error.h)・[UTF 変換の宣言](https://github.com/simdutf/simdutf/blob/v9.2.0/include/simdutf/implementation.h)・[変換の試験](https://github.com/simdutf/simdutf/blob/v9.2.0/tests/convert_utf16_to_utf8_safe_tests.cpp)

## 旧結果だけで判別できない差

- Base64 を部分入力で止める設定にした `QWJy YQ` では、詳細 API は入力 4 文字の消費と `Abr` の出力を返した。消費数を 7 に置き換えても、旧 API に対応する成功・出力長・バイト列は同じになる。
- UTF 変換では、完了（空入力）、容量不足、サロゲートの異常がいずれも旧 API で 0 になった。異常が先頭で見つかった入力について詳細結果の理由だけを容量不足に置き換えても、旧結果は 0 のままになる。
- UTF 変換が `A` を出力して次の位置でサロゲートの異常を検出した例では、出力した接頭辞を `B` に置き換えても、旧 API が公開する結果は変わらない。

上の置き換えは採点を校正するために観測値に施した。実際の公開版の差として観測したものではない。詳細 API の目的には、終了理由、入力位置、書き込み量、バイト列それぞれの契約が要る。旧利用側が生きていることを確認する比較と、詳細 API が追加の契約を満たすことを確認する比較を併用する。 [各版の観測と三つの反例](../measurements/simdutf-observations.json)

## Coctra での再現と対照

UTF-16LE → UTF-8 のスカラー版を、構造操作から構築してネイティブ実行した。変換は原因・消費コード単位数・出力バイト数をレコードで返す。Kernel は宣言した投影から、一回の変換で旧来の件数を返すラッパーを合成した。v9.1.0 の旧 API から取得した 104 件と、v9.2.0 の詳細 API から取得した 104 件を順に保存し、合わせて 208 件の合格を確認した。別の C ABI 利用側から、104 件の旧戻り値と容量境界、旧 API が報告する 87 件の書き込みを確認した。評価対象はこのスカラー変換と試験用 C ABI。上流の SIMD 実装、全 API、既存バイナリとの互換性は未評価。 [採点器](../../benchmarks/simdutf_compatibility.py)・[実測結果](../measurements/simdutf-compatibility.json)

サロゲート異常時に消費数だけを 1 増やす変更を入れた。3 方式とも旧結果の回帰は 0 件で、同じ 17 件の詳細例が差を検出した。Coctra は `verify:true` の確定を拒否し、検査を外して確定させた作業版も `review` で同じ 17 件を基準版からの回帰と判定した。C++ は公開 simdutf の結果、Rust は標準の `decode_utf16` と `encode_utf8` を使う対照で、両方に同じ詳細観測を与えた。試験の準備・実行を通じて選んだ判断と工数は未計測で、回帰検出数に差が生まれるという仮説はこの例では支持されなかった。 [採点データ](../measurements/simdutf-compatibility.json)・[Rust の対照](../../benchmarks/provenance/simdutf_std.rs)

次に検証する余地は複数の変更を通じた契約の維持にある。旧契約は異常時に書き込み先の内容を規定しないので、同じバッファを渡して戻り値だけを確認した。観測する項目と、委譲の変更で承認が必要な箇所を維持する費用を、テストと型付きラッパーを使う対照と比較する。 [出力条件の保存](../PROTOCOL.md#戻り値と出力バッファを同時に検査する)・[変更レビューの評価](../EVALUATION.md#変更レビューの評価)

```sh
python3 benchmarks/provenance/simdutf_observations.py /path/to/simdutf
cargo build --release --locked
python3 benchmarks/simdutf_compatibility.py /path/to/simdutf
```

観測の再現には指定する Git リポジトリに 4 リリース、3 方式の比較には v9.1.0 と v9.2.0 のコミットが必要。ビルドと利用側の実行は一時ディレクトリで行う。
