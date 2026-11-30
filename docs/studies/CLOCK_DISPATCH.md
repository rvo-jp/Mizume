# クロック API の移行で保存できる動作
<!-- authority: unknown -->

既存の API を廃止するとき、同じ名前を持つ関数すべてを変換する必要があるか。Linux の PIC32 クロックドライバーで、変換前のフレームワークがどの関数を呼んでいたかを起点に、保存できる動作を調べた。比較対象は Coccinelle による上流の一括変換と二つの後続修正。 [移行](https://github.com/torvalds/linux/commit/e9f039c08cdc9b38665aee9a88ae21f59c09ba8c)・[関数定義の修正](https://github.com/torvalds/linux/commit/7d85cd8730ab7701a1cafd0db0d7b6b1f6cfbb91)・[登録表の修正](https://github.com/torvalds/linux/commit/d93faac66dc04650d924f8f9584216d14f48fb14)

旧フレームワークは `determine_rate` を優先し、未登録のときに `round_rate` を呼んだ。PIC32 のシステムクロックには両方が登録されていた。上流の一括変換後は同じフィールドの初期化が二つあり、Clang の `-Werror=initializer-overrides` で検出できた。登録表から二つのスロットだけを取り出して実行すると、後続修正の前後とも選ばれるのは同じ関数だった。

参照クロックでは事情が違う。旧 `roclk_round_rate` は登録されたコールバックではなく、選択済みの関数が親候補ごとに周波数を試算するためのヘルパーだった。一括変換はこの関数まで改名した。重複定義を取り除いた上流版は、試算に各候補の周波数ではなく要求に格納された親周波数を使う。

| 比較 | 観測結果 |
| --- | --- |
| 旧版と二つの修正後の参照クロック | 676 入力中 279 件で戻り値または要求の更新結果が異なり、186 件で選択した親が異なった。 |
| 旧版と登録表を起点に変換した候補 | 同じ 676 入力で差は 0 件。参照クロックの選択関数とヘルパーの本体は旧版とバイト単位で一致した。 |
| 旧スロットだけが登録されていた PIC32 の二つの表 | 旧関数をそのまま呼ぶアダプターを生成。正・零・負の戻り値と親周波数の更新を模擬関数で検査した。 |

試験では 12・16・24・25・48 MHz から異なる二つの親を順序付きで選んだ。最初に選択した親を両方試し、要求を 1 MHz から低い方の親まで 1 MHz 刻みで変え、実際の関数本体をホスト上で実行した。例えば、親が 12・16 MHz、初期選択が 12 MHz、要求が 5 MHz のとき、旧版の戻り値は 5,001,221、選択は 16 MHz の親。上流修正後は 5,003,257 と 12 MHz の親だった。この試験が観測するのは関数と要求構造体であり、実機で望ましい周波数は別途仕様を要する。 [入力条件・全段階の登録表・観測値](../measurements/clock-dispatch-e9f039c.json)

**自動化の境界。** 旧版の `drivers/clk` の C ソース 1,064 件で、名前付きフィールドの初期化を構文から読めた登録表 728 件のうち、11 件に両方のスロットがあった。`clk_divider_ops.round_rate` は別ファイルから直接呼ばれている。共通フレームワークで選ばれないことだけで公開スロットを削除すると、この呼び出しを見落とす。マクロ展開後や外部利用側までの完全な参照解析はこの調査の範囲外。今回の変換は旧 PIC32 ソースを対象とする研究用で、製品 Kernel の操作には組み込んでいない。

旧動作を保つ要求の下では、呼び出し規則と既存の本体を使い回すことで、エージェントが算術や同点時の選択を再構成する仕事を省ける。ただし同じ変換と検査は既存言語のツールでも実行できる。この事例単独では Rust・C++ に対する費用差を説明できず、高コストなエージェント反復の対象から外す。

## 再現

Linux 上流の Git リポジトリを `linux_repo` に、空の出力先を `work_dir` に指定する。Mizume のルートから Python 3.10 以降、tree-sitter 0.24.0、tree-sitter-c 0.23.4 と Clang を使用する。

```sh
old_rev=5c2b6d0fdb637ee840f03127fabcff00a69845dc
driver=drivers/clk/microchip/clk-core.c
git -C "$linux_repo" archive "$old_rev" drivers/clk | tar -xf - -C "$work_dir"
cp "$work_dir/$driver" "$work_dir/old.c"
cp "$work_dir/drivers/clk/clk.c" "$work_dir/framework.c"
git -C "$linux_repo" show "e9f039c08cdc:$driver" > "$work_dir/converted.c"
git -C "$linux_repo" show "7d85cd8730ab:$driver" > "$work_dir/function_fix.c"
git -C "$linux_repo" show "8f0b4cce4481:$driver" > "$work_dir/before_fix.c"
git -C "$linux_repo" show "d93faac66dc0:$driver" > "$work_dir/fixed.c"
python benchmarks/provenance/clock_dispatch.py "$work_dir" > "$work_dir/result.json"
cmp "$work_dir/result.json" docs/measurements/clock-dispatch-e9f039c.json
```
