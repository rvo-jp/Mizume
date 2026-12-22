# 構造操作の再生例
<!-- authority: agent -->

JSON Lines の操作列を `mizume session` に渡して、SPG の作成、編集、検証、ネイティブ実行を再現できます。

## 作成から変更と回復まで

[Mizume をビルド](../docs/guide/DEVELOPMENT.md#この作業ツリーのビルド)した後、リポジトリのルートから実行します。[初版の構築](create.jsonl)と[仕様変更](update.jsonl)を順に適用し、初版を別ファイルに保存します。

```sh
mizume_repo="$PWD"
mizume_review_dir="$(mktemp -d)"
(
  set -eu
  cd "${mizume_review_dir:?}"
  mizume="$mizume_repo/target/release/mizume"
  "$mizume" session demo.spg.json < "$mizume_repo/examples/create.jsonl" > create-responses.jsonl
  cp demo.spg.json before.spg.json
  "$mizume" session demo.spg.json < "$mizume_repo/examples/update.jsonl" > update-responses.jsonl
  initial=0
  ./demo-v1 || initial=$?
  updated=0
  ./demo-v2 || updated=$?
  printf '初版 %s\n変更後 %s\n' "$initial" "$updated"
  test "$initial" -eq 30
  test "$updated" -eq 56
)
```

初版は終了コード30、変更後は56を返します。応答ログには、型や構造のエラーを起こしてから回復する過程も含まれます。

### 変更のレビュー

同じシェルで、保存した初版と変更後の SPG を比較します。

```sh
"$mizume_repo/target/release/mizume" call "$mizume_review_dir/demo.spg.json" \
  review '{"base":"before.spg.json","section":"boundaries"}'
```

2ノードが更新され、実行入口1件が影響を受けます。静的検査の結果と、外部利用側の検証状況が応答に入ります。 [レビューの操作](../docs/reference/VERIFICATION.md#変更範囲と検証状況を確認する)

TSV の構造操作からネイティブ実行までを試すには、この作業ツリーで [TSV 集計の実行手順](https://github.com/rvo-jp/Mizume/blob/main/README.md#最初のプログラムを動かす)を使う。
