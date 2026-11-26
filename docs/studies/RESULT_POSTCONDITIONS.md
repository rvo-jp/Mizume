# 承認した出力条件の検証

実装の旧版との互換性に加え、製品が要求する戻り値の範囲や入出力の関係も検査する。Mizume では、独立して承認した条件を SPG 上の真偽値関数で表す。条件関数は対象関数の引数を順に取り、最後の引数として実際の戻り値を受け取る。Kernel は対象と承認済みの条件を合成し、条件が偽になる入力の有無を全入力について調べる。 [Dafny の事後条件](https://dafny.org/dafny/OnlineTutorial/guide.html#pre--and-postconditions)・[Kani の関数契約](https://model-checking.github.io/kani/reference/experimental/contracts.html)

条件は選択した Git コミットの SPG にある公開関数から取得する。作業版の同名の関数が変わっても、選択した承認内容を使う。元の実装が存在しない新規 API にも適用できる。小さな統合試験では、結果が 0〜9 である条件に対して 3 を返す版と 7 を返す版が合格し、10 を返す版は具体的な反例を返した。 [操作と対象範囲](../AGENT_INTEGRATION.md#変更範囲と検証状況を確認する)・[統合試験](../../benchmarks/compatibility/test_postcondition.py)

## QOI の出力条件

差分デコードで、各色成分が 0〜255 の範囲にあり、透明度が前の画素と同じである条件を作った。正常な実装は両方を満たした。赤と透明度の取り違えを入れた版は保存例 8 件を通り、同じ故障を含む旧版との全入力比較でも一致した。作業版の条件関数を常に真に変更しても、承認した Git 版の条件を指定した検査は反例を見つけた。その入力で実際の上流 C デコーダーは透明度 10、故障を含む Mizume の C 入口は 255 を返した。 [試行記録](../measurements/qoi-postcondition.json)・[比較した上流の処理](https://github.com/phoboslab/qoi/blob/ffb2d2cb74a1de60819b21b939f7209aa53e91c1/qoi.h#L561)

QOI の比較式を個別に測ると、従来の算術正規化と SMT の構成は 1 秒で判断できず、固定長ビットベクトル向けの処理では約 0.03 秒で反例が存在しないと判定した。互換性の検査では従来の構成を維持し、出力条件の検査では後者を使う。いずれも判定不能を報告し、反例は対象と条件を別々にネイティブ実行して確認する。

C++ の CBMC と Rust の Kani でも同じ出力条件をハーネスに記述し、正常な版を受理して故障版を拒否できた。条件が自然言語の要求を十分に表すかは、独立した期待値とレビューで確かめる。承認した出力条件を保持要求にすると、発行、統合、履歴修復の確定前にも適用できる。故障を含む QOI の発行を再試行し、保持条件が反例を返して成果物の公開を止めることを確認した。同等の条件を使ったときの三方式の準備・維持費用は今後の比較対象になる。 [対照の実行記録](../measurements/qoi-postcondition-controls.json)

## PNG の同点規則から実装を選ぶ

Paeth 予測は、左・上・左上の値に対して距離を求め、同点の場合は左、上、左上の順に選ぶ。この規則を承認してから、新しい公開関数の Hole と候補となる実装二つを作った。どちらも保存例を通るが、上と左上が同点のときに優先順位を守るのは一方だけ。 [PNG 第三版の Paeth 予測](https://www.w3.org/TR/png/#filter-type-4-paeth)

保存例だけを使う `complete_call` は二つの候補を返した。承認した条件を加えると、Kernel は二つを照合し、違反した方を除いた。残る候補で保存例を実行し、一つの発行要求で動的ライブラリを生成した。4,096個のグレースケール PNG を libpng 1.6.49 で実際にデコードし、選ばれた実装の結果がすべて一致した。除外した候補を単独でビルドすると16件が違った。たとえば左・上・左上が `(0, 3, 1)` のとき、libpng は3、除外した方は1を返した。 [3回の実測](../measurements/png-paeth-selection.json)

発行要求の引数は141バイト、発行までの中央値は2.820秒だった。承認版には距離計算の補助関数などを含む111ノードがあり、条件の構築はこの発行時間に含まれない。条件だけで選べる場合、複数の候補が条件を満たす場合、ソルバーが使えない場合は統合試験で確認した。 [呼び出し構築の試験](../../benchmarks/compatibility/test_postcondition_synthesis.py)

同じ二つの候補と条件を C++ と Rust でも用意した。CBMC と Kani は正しい方をそれぞれ受理し、同点で誤る方を拒否した。両方式とも、ビルドした正しい候補は libpng の4,096件と一致し、故障版は同じ16件で違った。対照では条件ハーネスと候補の実行をスクリプトで組み合わせた。Mizume では、保存した承認条件を新しい API の確定と発行にそのまま使った。比較には今後、条件と連携手段の準備費用も含める。 [C++ と Rust の対照結果](../measurements/png-paeth-controls.json)

## 候補を区別する入力を求める

上と左上が同点の場合の事後条件を登録せず、同じ Paeth の保存例で二候補が残る状態を検証した。Kernel は戻り値が異なる入力を求め、両候補をネイティブ実行して結果を確認した。入力の下位8ビットは `(117, 150, 128)` で、結果は150と128に分かれた。両候補は入力を8ビットに正規化するため、この組で libpng を実行し、150を受け入れ条件にした。到達不能な戻り値を送る試験では、条件も成果物も保存されなかった。

回答後、保持例の追加と候補の確定・発行を一度の要求で実行した。条件を追加してから別の要求で確定する経路も、同じ回答を与えて動作を照合した。両経路を含む3回の試行では、回答後のツール呼び出しは2回から1回、当初の照会を含む引数は439バイトから415バイトになった。候補を区別する応答は中央値2.014秒、回答から発行までは1.921秒。発行した実装は libpng との4,096件の独立比較に合格した。この経路では一入力に対する期待値を確定しており、全入力の条件は上の試験で扱った。 [実行記録](../measurements/png-paeth-decision.json)・[判断を反映する操作](../PROTOCOL.md#保存した条件から呼び出し先を選ぶ)

## 再現

固定版の QOI と Z3 を用意する。PNG の比較では `pkg-config` で選べる libpng を使用し、実際にロードした版の番号を照合する。 [QOI とソルバーの環境](SCALAR_COMPATIBILITY.md#再現)

```sh
cargo build --release --locked
python3 -m benchmarks.qoi.qoi_postcondition /path/to/qoi --z3 /path/to/z3
python3 -m benchmarks.qoi.qoi_postcondition_controls --cbmc /path/to/cbmc --kani /path/to/kani-driver
python3 -m benchmarks.compatibility.png_paeth_selection --z3 /path/to/z3
python3 -m benchmarks.compatibility.png_paeth_decision --z3 /path/to/z3
python3 -m benchmarks.compatibility.png_paeth_controls --cbmc /path/to/cbmc --kani /path/to/kani-driver
```
