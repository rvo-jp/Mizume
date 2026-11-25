# 承認した出力条件の検証

実装の旧版との互換性に加え、製品が要求する戻り値の範囲や入出力の関係も検査する。Coctra では、独立して承認した条件を SPG 上の真偽値関数で表す。条件関数は対象関数の引数を順に取り、最後の引数として実際の戻り値を受け取る。Kernel は対象と承認済みの条件を合成し、条件が偽になる入力の有無を全入力について調べる。 [Dafny の事後条件](https://dafny.org/dafny/OnlineTutorial/guide.html#pre--and-postconditions)・[Kani の関数契約](https://model-checking.github.io/kani/reference/experimental/contracts.html)

条件は選択した Git コミットの SPG にある公開関数から取得する。作業版の同名の関数が変わっても、選択した承認内容を使う。元の実装が存在しない新規 API にも適用できる。小さな統合試験では、結果が 0〜9 である条件に対して 3 を返す版と 7 を返す版が合格し、10 を返す版は具体的な反例を返した。 [操作と対象範囲](../AGENT_INTEGRATION.md#変更範囲と検証状況を確認する)・[統合試験](../../benchmarks/test_postcondition.py)

## QOI の出力条件

差分デコードで、各色成分が 0〜255 の範囲にあり、透明度が前の画素と同じである条件を作った。正常な実装は両方を満たした。赤と透明度の取り違えを入れた版は保存例 8 件を通り、同じ故障を含む旧版との全入力比較でも一致した。作業版の条件関数を常に真に変更しても、承認した Git 版の条件を指定した検査は反例を見つけた。その入力で実際の上流 C デコーダーは透明度 10、故障を含む Coctra の C 入口は 255 を返した。 [試行記録](../measurements/qoi-postcondition.json)・[比較した上流の処理](https://github.com/phoboslab/qoi/blob/ffb2d2cb74a1de60819b21b939f7209aa53e91c1/qoi.h#L561)

QOI の比較式を個別に測ると、従来の算術正規化と SMT の構成は 1 秒で判断できず、固定長ビットベクトル向けの処理では約 0.03 秒で反例が存在しないと判定した。互換性の検査では従来の構成を維持し、出力条件の検査では後者を使う。いずれも判定不能を報告し、反例は対象と条件を別々にネイティブ実行して確認する。

C++ の CBMC と Rust の Kani でも同じ出力条件をハーネスに記述し、正常な版を受理して故障版を拒否できた。条件が自然言語の要求を十分に表すかは、独立した期待値とレビューで確かめる。承認した出力条件を保持要求にすると、発行、統合、履歴修復の確定前にも適用できる。故障を含む QOI の発行を再試行し、保持条件が反例を返して成果物の公開を止めることを確認した。同等の条件を使ったときの三方式の準備・維持費用は今後の比較対象になる。 [対照の実行記録](../measurements/qoi-postcondition-controls.json)

## 再現

固定版の QOI と Z3 を用意する。 [QOI とソルバーの環境](SCALAR_COMPATIBILITY.md#再現)

```sh
cargo build --release --locked
python3 benchmarks/qoi_postcondition.py /path/to/qoi --z3 /path/to/z3
python3 benchmarks/qoi_postcondition_controls.py --cbmc /path/to/cbmc --kani /path/to/kani-driver
```
