# 構造操作の再生例

JSON Lines の操作列を `mizume session` に渡して、SPG の作成、編集、検証、ネイティブ実行を再現できます。

## 準備

[必要なツール](../README.md#再現)を用意し、リポジトリのルートで次を実行します。

```sh
cargo build --locked
repo="$PWD"
demo_dir="$(mktemp -d)"
```

[作成と更新のデモ](../README.md#再現)では、`create.jsonl` と `update.jsonl` を順に適用し、二つの実行ファイルの終了コードを比較します。

## 変更のレビュー

作成直後の SPG を基準版として保存し、仕様変更後に影響する公開境界を取得します。上の準備から続けて実行できます。

```sh
review_dir="$(mktemp -d)"
(
  cd "$review_dir" || exit 1
  "$repo/target/debug/mizume" session demo.spg.json < "$repo/examples/create.jsonl" > /dev/null &&
  cp demo.spg.json before.spg.json &&
  "$repo/target/debug/mizume" session demo.spg.json < "$repo/examples/update.jsonl" > /dev/null &&
  "$repo/target/debug/mizume" call demo.spg.json review '{"base":"before.spg.json","section":"boundaries"}'
)
```

この変更では 2 ノードが更新され、実行入口 1 件が影響を受けます。静的検査の結果と、外部利用側の未検証状態が応答に入ります。Git のコミットを基準に比較する方法もあります。[レビューの操作](../docs/AGENT_INTEGRATION.md#変更範囲と検証状況を確認する)

## 実行時入力と配列

[配列を使う集計例](tally.jsonl) は、選んだ区分のカウントを更新した結果を返します。入力は区分番号、増分、有効化フラグです。この例は `tally.spg.json` に保存します。

```sh
(
  cd "$demo_dir" || exit 1
  "$repo/target/debug/mizume" session tally.spg.json < "$repo/examples/tally.jsonl"
  ./tally 1 7 true
  printf 'tally exit: %s\n' "$?"
)
```

保存済みの 6 入力が `verify` で検証され、上の直接実行は終了コード 21 を返します。

## TSV ファイルの集計

[TSV 集計の構造操作](tsv.jsonl) は、可変長のファイルを読み取り、区分ごとの集計結果を出力ファイルに発行します。構造操作で作成したグラフを保存し、正常・異常経路の 5 条件を `verify` で確認します。

```sh
(
  cd "$demo_dir" || exit 1
  "$repo/target/debug/mizume" session aggregate.spg.json < "$repo/examples/tsv.jsonl"
  printf 'A\t4\nB\t5\nA\t3\n' > input.tsv
  ./aggregate input.tsv output.tsv
  cat output.tsv
  python3 "$repo/benchmarks/files/tsv.py" ./aggregate --task tsv-sum --stage change
)
```

`output.tsv` には `A` が 7、`B` が 5、`C` と `D` が 0 の 4 行が出力されます。 [比較仕様](../docs/benchmarks/TSV_BENCHMARK.md)

## バイナリ処理

- 16 進デコーダーは大文字入力への対応と、上限値の回帰からの復旧を再現します。[再生手順](../docs/benchmarks/HEX_BENCHMARK.md#構造操作での再現)
- ランレングス展開は最大 8 MiB まで展開し、上限を超えた場合に既存の出力を保持します。[再生手順](../docs/benchmarks/RLE_BENCHMARK.md#構造操作での再現)
- バイト頻度表は各バイトの回数を TSV に集計し、並び順の変更とサイズ上限の回帰修正を再現します。[再生手順](../docs/benchmarks/HISTOGRAM_BENCHMARK.md#再現)
- 長さ付きレコードの抽出はレコード境界を検査し、抽出する種別を追加します。[再生手順](../docs/benchmarks/FRAME_BENCHMARK.md#構造編集例の再現)

### 四環境での再生と採点

16 進デコーダー、ランレングス展開、バイト頻度表、長さ付きレコード抽出を、macOS と GNU/Linux の arm64・x86_64 で構造操作から再生した。各項目で初版・仕様変更・復旧をビルドし、各環境で249件の実行と、出力制限下で旧ファイルを保持する12件がすべて合格した。同じプログラムを再生した最終 SPG は環境間でバイト単位に一致した。x86_64 は macOS で Rosetta、GNU/Linux で QEMU ユーザーモードを使った。 [環境とコンパイラ](../docs/ARCHITECTURE.md#ネイティブ出力のアーキテクチャ)・[各段階の採点](../docs/measurements/portable-file-clis.json)

```sh
cargo build --release --locked
python3 -m benchmarks.native.portable_file_clis
```

別の対象用にビルドした処理系を使う場合は、その実行ファイルを `--binary` で指定する。
