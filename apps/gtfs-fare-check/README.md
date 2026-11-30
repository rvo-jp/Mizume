# gtfs-fare-check
<!-- authority: unknown -->

GTFS-Fares V2 の `fare_products.txt` からUSDの運賃を検査し、件数とセント単位の範囲を一行で返す。対応する小数桁は2桁まで。十進値から直接整数へ変換する。 [GTFSのファイルと金額の形式](https://gtfs.org/documentation/schedule/reference/#fare_productstxt)・[固定小数点の標準モジュール](../../stdlib/README.md#fixed_decimal)

```sh
gtfs-fare-check fare_products.txt
gtfs-fare-check - < fare_products.txt
```

```json
{"records":96,"min_cents":0,"max_cents":2200}
```

最初の行に `amount` と `currency` が一つずつ必要。列順は任意。各行のCSVの構造・文字コード・列数を検査し、成功時だけ結果を標準出力へ送る。ヘッダーだけなら最小額と最大額は `null`。出力の数値は符号なし64ビットの範囲を取り得る。ファイルは4 MiB、LFを除く一行は64 KiBまで。商品や媒体の識別子、運賃規則、他の表との参照は別の検査を要する。

不正な入力では終了値65で、最初の診断を標準エラーに返す。レコード番号はヘッダーから数える。読み取りに失敗した場合は終了値74、引数の誤りは64。 [入力ファイルの要件](https://gtfs.org/documentation/schedule/reference/#file-requirements)

## ビルド

リポジトリのルートで開発版をビルドしてから実行する。生成前に保存した出力と診断を照合する。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/stdlib/text.spg.json" "$repo/stdlib/io.spg.json" "$repo/stdlib/numeric.spg.json" \
  "$repo/apps/gtfs-fare-check/fare.component.json" "$work/"
(
  cd "$work"
  "$repo/target/release/mizume" call fare.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"fare.component.json"}],"output":"gtfs-fare-check","receipt":"summary"}'
)
```

[構造コンポーネントと発行条件](fare.component.json)・[実データの照合](../../docs/studies/GTFS_CALENDAR_INGEST.md#運賃をセント単位で検査する)
