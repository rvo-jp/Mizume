# Git の文字列複製で、過去の一括変更から何を引き継げるか
<!-- authority: unknown -->

Git は 2016 年に、コピー元が存在する場合だけ文字列を複製するコードを、NULL を受け取れる関数の呼び出しへ一括変換した。2021 年に規則を削除した際、メンテナーは「コピー元が NULL のとき、既存のコピー先を保持する」という挙動が失われると指摘した。この履歴を開発用の事例として、Kernel に任せられる適用範囲の調査と、通常のツールで同じ仕事を引き受けられる範囲を調べた。 [導入した変更](https://github.com/git/git/commit/13092a916d7b8211fd828a6a7ee0d3cefff995e1)・[規則を削除した理由](https://github.com/git/git/commit/08bdd3a1851cca1cebed0c5a26d1d4fcd5a73d16)

## 過去の編集とその適用条件

代入と条件分岐を認識する小さな文法を手で用意し、2016 年の `refs.c` の一変更から新旧の関数名と引数・代入先の対応を抽出した。Coccinelle に渡すと、製品コード 6 ファイルの 10 か所が変わり、全ファイルの Git blob ID が上流の変更後と一致した。

旧版の `receive_status` に、受け取ったステータス（成功・拒否）、メッセージ（なし・空・文字列）、元のコピー先（NULL・空文字列・既存文字列）の 18 通りを与えた。4 通りで変更前後の出力が異なった。例えばメッセージなしの成功応答を既存値 `"prior"` に適用すると、旧版は値を保持し、変換後は NULL を格納する。これはデコード済みのパケットを渡して実関数で観測した差であり、CLI から当該初期状態に到達するかは未確認。

この結果から、観測した挙動を保存する候補条件として「コピー元が非 NULL、またはコピー先が NULL」を得た。3 版で候補箇所を走査し、Clang Static Analyzer にこの条件を問い合わせた。翻訳単位をまたぐ解析では各版の `wrapper.c` を索引に加えた。表の件数は、関数入口から解析した経路で `TRUE` だけが報告された箇所数。解析されなかった経路や外部呼び出し元は保証範囲に含まない。 [Clang の翻訳単位間解析](https://clang.llvm.org/docs/analyzer/user-docs/CrossTranslationUnit.html)

| Git の版 | 元の書式で一致 | 波括弧も許した一致 | 単一翻訳単位で TRUE のみ | wrapper.c を加えて TRUE のみ |
| --- | ---: | ---: | ---: | ---: |
| 2016 年、規則導入の直前 | 10 | 10 | 6 | 8 |
| 2021 年、規則削除の直前 | 0 | 5 | 4 | 4 |
| v2.49.0 | 1 | 1 | 0 | 1 |

2021 年の 5 か所を変更し、元の版と変更版で参照レコードのコピー 3 通りとログレコードのコピー 81 通りをそれぞれ実行した。通常のアロケータで全例の内容・複製先の独立性を確認し、解放まで実行できた。解析に残った疑義と実行した入力の範囲は別々に記録している。後年の 6 か所は規則に一致した候補で、上流が変更を要求した件数には算入しない。 [各箇所の解析結果と反例](../measurements/git-change-rule.json)

## 通常ツールとの比較と採否

同じ例と両関数の定義を利用して、既存の条件分岐を保持し、その内側の関数名だけを置き換えた。実行した 18 通りで旧版と一致し、3 版で触れた計 8 翻訳単位の全てで Apple Clang 21.0.0、arm64、`-O2` のアセンブリ出力まで元とバイト単位で一致した。この比較の対象は挙動を保持したヘルパー移行。分岐の除去を製品要件に含める場合は、別途その適用条件を満たす必要がある。

編集例から変換候補を得る作業、反例が成立する条件の分類、参照先の実装を使った解析は通常のツールでも実行できた。観測対象の選択、テスト用の初期状態、比較する挙動、変換文法は人が指定した。3 版から実運用での例外頻度やモデルの費用は推定できない。この変換だけを対象とする高コストなエージェント比較は見送る。

## 再現

macOS arm64 で Python 3、Git、Apple Clang 21.0.0、Coccinelle 1.3.3 を使用した。リポジトリのルートから次を実行する。配布物を再配置した場合は `--spatch` と `--cocci-lib` で実行ファイルと標準規則の絶対パスを渡す。

```sh
work=.benchmarks/git-rules
mkdir -p "$work"
change=13092a916d7b8211fd828a6a7ee0d3cefff995e1
curl -fsSL "https://api.github.com/repos/git/git/commits/$change" -o "$work/$change.json"
for rev in 74eeaf7b72a94bd3e0ff275edb90e6ee2423b529 6cd33dceed60949e2dbc32e3f0f5e67c4c882e1e 683c54c999c301c2cd6f715c411407c413b1d84e
do
  curl -fsSL "https://codeload.github.com/git/git/tar.gz/$rev" -o "$work/$rev.tar.gz"
done
python3 benchmarks/provenance/git_change_rule.py "$work" > "$work/result.json"
diff -u docs/measurements/git-change-rule.json "$work/result.json"
```
