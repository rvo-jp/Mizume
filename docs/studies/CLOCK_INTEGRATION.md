# 二つの変更の統合時に検証先を選ぶ
<!-- authority: unknown -->

MT8195 のクロック修正には、別々のブランチで開発された二つの前提がある。一方は GPU のゲートがつながる親クロックを変え、他方は親に周波数を問い合わせる手順を変えた。コールバックを追加したコミットの親版だけを読むと、上流が実機で観測した経路を復元できない。エージェントがどのリビジョンを読み、どの機種のテストを選ぶかという仕事を、通常の Git と C の解析に移せるかを検査した。 [ゲートの接続変更](https://github.com/torvalds/linux/commit/a5f7bf5458c2cf6730106e16a6373638a0e5ed1e)・[フレームワークの変更](https://github.com/torvalds/linux/commit/262ca38f4b6eb418b20b8e1d6d8495c6a98727c1)・[MT8195 と MT8192 の実機報告](https://github.com/torvalds/linux/commit/b05ea3314390e9cb3c27cf2928d48e38fef97050)

## 入力と方法

対象は報告で比較された 2 SoC。両機種名で始まるクロックドライバー 32 ファイルと、共有ヘッダー・登録処理・フレームワーク 10 ファイルを入力にした。Clang のプリプロセッサでクロック表のマクロを展開し、C の初期化子、親の名前配列、直接の mux 登録、操作表の `determine_rate` を読む。登録処理がどの操作表を結び付けるかは人が定義した対応を使い、その前提になるコードを各版で照合する。構成ファイルの選択、SoC、分析する種類と操作を研究者が指定した開発事例である。

各ゲートから、宣言上選べる親をたどる。経路にはゲート・mux の種類、周波数を決めるコールバックの有無、フレームワークの転送方式を記録する。PLL または解析対象外の親に達したら探索を止める。ゲート名を指定せず全件を調べ、統合版に現れた経路のうち次の二条件を別々に数える。

1. 同じゲートで、両枝のどちらにも同じ種類の経路がない。
2. 同じ SoC の全ゲートを調べても、両枝のどちらにも同じ種類の経路がない。

この比較で観測するのは宣言上の組み合わせである。実際に選ばれる親、到達する実行経路、機器への搭載、未対応の分周器・固定係数の先、数値の許容範囲はモデルに含めていない。起動済み Linux では既存の `clk_summary` や `clk_possible_parents` からも情報を取得できる。今回は実機に接続していない。 [Linux のクロック情報表示](https://github.com/torvalds/linux/blob/589a2004881f0941ca46146a5de68b3666d1d54a/drivers/clk/clk.c#L3369)

## 履歴を独立に照合した結果

`a7b78be` の第一親を機種構成側、その第二親 `b05ea33` をコールバック修正済みの側とした。修正前の比較には第二親の直前 `589a200` を使う。共通祖先 `568035b` から第一親と修正前の側を比較すると、対象中で変更されたのはそれぞれ 22 ファイルと 2 ファイル。両方が変更したのはフレームワークの 1 ファイルだけである。 [統合コミットと両親](https://github.com/torvalds/linux/commit/a7b78befbce2e79425224d57c05275083cf7ed61)

| 読んだ版 | MT8195 のゲートの直接の親 | 親用の要求を作る処理 | MediaTek mux の周波数決定コールバック |
| --- | --- | --- | --- |
| 第一親（機種構成側） | `mfg_ck_fast_ref`、汎用 mux | 旧方式 | なし |
| 第二親の直前 | `top_mfg_core_tmp`、MediaTek mux | あり | なし |
| 第二親（コールバック修正済み） | `top_mfg_core_tmp`、MediaTek mux | あり | あり |
| 第一親と修正前を三者マージ | `mfg_ck_fast_ref`、汎用 mux | あり | なし |
| 公開された `next-20221011` | `mfg_ck_fast_ref`、汎用 mux | あり | なし |
| 実際の統合コミット | `mfg_ck_fast_ref`、汎用 mux | あり | あり |

修正の前後とも Git は 42 ファイルをテキスト競合なしで統合した。修正を含めた再生は 42/42 ファイルで実際の統合版と一致した。修正前の再生は当時の日次ツリーと 41/42 ファイルで一致し、差があった `drivers/clk/clk.c` も今回抽出した経路の集合は同じだった。実機報告には日次タグに追加変更があることを表す `+` が付くため、報告者のバイナリとの同一性は未確認。 [固定した日次ツリー](https://kernel.googlesource.com/pub/scm/linux/kernel/git/next/linux-next-history/+/b9f85101cad3397ef1e509909602a90e257ab9d8)

修正前の統合で MT8192 の 303 ゲートのうち両条件に該当するのは 0 個。MT8195 の 472 ゲートでは条件 1 に GPU と HDMI の 2 個が該当し、条件 2 では GPU の `mfg_bg3d` だけが残った。HDMI で観測した「ゲートから解析対象外に出る」形は他のゲートに既にある。MT8195 の GPU は汎用 mux を経て MediaTek mux または PLL へ進み、MT8192 の GPU の経路では二段の mux がともに MediaTek 型である。日次ツリーからも同じ結果を得た。 [全件の集計と抽出した経路](../measurements/clock-topology-a7b78be.json)

## 見落とす変更と費用判定

**検証先の選択には使える。修正の要否は決められない。** 修正前に対象の操作を持たない MediaTek mux の宣言は両機種に計 175 個あり、コールバックの有無だけで報告対象を選ぶと範囲が広い。一方、修正後の正規の統合でも GPU は「新しい組み合わせ」に選ばれる。ハンドラーを持つ mux がこの組み合わせに現れるのも初めてだからである。このゲートが選ばれなかった版を合格とすることもできない。

実在の負の対照 `72d38ed` では、MT8195 の GPU の低速側の mux から 2 個の PLL 由来の候補が削除された。前後の具体的な親の一覧は 4 件から 2 件に変わるが、コールバックと部品の種類に要約すると両条件とも全ゲートで 0 件となる。許される周波数や電力の条件を識別子から復元できる保証はない。既存ソース上の経路が新しいという条件を、自動承認や不具合判定に使う案は棄却する。 [削除された候補と上流の判断](https://github.com/torvalds/linux/commit/72d38ed720e97e0e5fe2ee48b3e5ba573dba193d)

Clang、Git、共通の抽出器だけで、8 個の固定リビジョンと統合の再生をモデル呼び出し 0 回で処理できた。エージェントが個別に 775 ゲートを調べる費用を比較の分母に入れると、従来方式を過小評価する。抽出器の作成、入力版の選定、経路の要約、実機との照合には人またはエージェントの作業が残る。同じ入力を使う両対照の 30% 以下になる費用差を裏付ける記録はなく、この事例での実エージェント反復は行わない。 [費用条件](VALUE_PROVENANCE.md#費用と次に検討する判断)

## 再現

`linux` に上記のメインライン履歴、`next_history` に日次タグのコミットを含む linux-next-history リポジトリのパスを指定する。Git、Clang、Python 3.10 以降を使う。以下を Mizume のルートで実行する。

```sh
work=$(mktemp -d)
python3 -m venv "$work/env"
py="$work/env/bin/python"
"$py" -m pip install tree-sitter==0.24.0 tree-sitter-c==0.23.4
PYTHONPATH=benchmarks/provenance "$py" -c 'from clock_topology import REVISIONS; print("\n".join(f"{k} {v}" for k,v in REVISIONS.items()))' > "$work/revisions"
while read -r key rev; do
  repo="$linux"
  if [ "$key" = daily ]; then repo="$next_history"; fi
  mkdir "$work/$key"
  git -C "$repo" archive "$rev" drivers/clk | tar -x -C "$work/$key"
done < "$work/revisions"
"$py" benchmarks/provenance/clock_topology.py "$work" > "$work/result.json"
diff -u docs/measurements/clock-topology-a7b78be.json "$work/result.json"
```
