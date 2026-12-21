# 構造操作の再生例
<!-- authority: agent -->

JSON Lines の操作列を `mizume session` に渡して、SPG の作成、編集、検証、ネイティブ実行を再現できます。

## 作成から変更と回復まで

[Mizume をビルド](../README.md#開発版の取得とビルド)した後、リポジトリのルートから実行します。[初版の構築](create.jsonl)と[仕様変更](update.jsonl)を順に適用し、初版を別ファイルに保存します。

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

## 実行時入力と配列

[配列を使う集計例](tally.jsonl) は、選んだ区分のカウントを更新した結果を返します。入力は区分番号、増分、有効化フラグです。ビルド後、リポジトリのルートから実行します。

```sh
(
  set -eu
  mizume_repo="$PWD"
  cd "$(mktemp -d)"
  "$mizume_repo/target/release/mizume" session tally.spg.json < "$mizume_repo/examples/tally.jsonl"
  result=0
  ./tally 1 7 true || result=$?
  printf 'tally exit %s\n' "$result"
  test "$result" -eq 21
)
```

保存済みの 6 入力が `verify` で検証され、上の直接実行は終了コード 21 を返します。

## TSV ファイルの集計

[最初のプログラムを動かす](../README.md#最初のプログラムを動かす)の例です。作成時は `verify` が正常・異常経路の5条件を実行します。リポジトリのルートで `cargo xtask check` を実行すると、集計結果も照合します。

[比較仕様と採点条件](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/TSV_BENCHMARK.md)

## バイナリ処理

- 16 進デコーダーは大文字入力への対応と、上限値の回帰からの復旧を再現します。[再生手順](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/HEX_BENCHMARK.md#構造操作での再現)
- ランレングス展開は最大 8 MiB まで展開し、上限を超えた場合に既存の出力を保持します。[再生手順](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/RLE_BENCHMARK.md#構造操作での再現)
- バイト頻度表は各バイトの回数を TSV に集計し、並び順の変更とサイズ上限の回帰修正を再現します。[再生手順](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/HISTOGRAM_BENCHMARK.md#再現)
- 長さ付きレコードの抽出はレコード境界を検査し、抽出する種別を追加します。[再生手順](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/FRAME_BENCHMARK.md#構造編集例の再現)

### 四環境での再生と採点

16 進デコーダー、ランレングス展開、バイト頻度表、長さ付きレコード抽出を、macOS と GNU/Linux の arm64・x86_64 で構造操作から再生した。各項目で初版・仕様変更・復旧をビルドし、各環境で249件の実行と、出力制限下で旧ファイルを保持する12件がすべて合格した。同じプログラムを再生した最終 SPG は環境間でバイト単位に一致した。x86_64 は macOS で Rosetta、GNU/Linux で QEMU ユーザーモードを使った。 [環境とコンパイラ](../docs/ARCHITECTURE.md#ネイティブ出力のアーキテクチャ)・[各段階の採点](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/native-portability/file-clis/results.json)

当時の四環境の試験は固定コミットから再現できる。 [実行手順](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/README.md)
