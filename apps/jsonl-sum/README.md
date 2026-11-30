# jsonl-sum
<!-- authority: unknown -->

JSON Lines の最上位オブジェクトから指定名の項目を選び、符号なし64ビット整数として合計する。名前を比較する際は、JSON のエスケープを解く。キーの引数は妥当な UTF-8 とし、空の名前も指定できる。指定名がない行は合計に加えず、読んだ件数には含める。

```sh
jsonl-sum measurements.jsonl bytes
jsonl-sum -- measurements.jsonl '-count'
jsonl-sum --help
```

成功時は、合計、加えた値の個数、処理した行数を標準出力に返す。入力は空でもよい。

```json
{"sum":42,"numbers":2,"rows":3}
```

値は `0` から `18446744073709551615` までの十進整数。負号、小数点、指数表記、文字列は `invalid_decimal`。一つの値が範囲を超えると `size_overflow`、合計が超えると `sum_overflow` を返す。不正な JSON、最上位の種別、指定名の重複も同じ行処理で検査する。最初に拒否した行で処理を止め、終了値65と1から始まる行番号を標準エラーに返す。失敗時に途中の合計は出力しない。

```json
{"error":"sum_overflow","line":3}
```

読み取りの上限は1 GiB、一行は1 MiB、JSONの入れ子は64段。ファイル操作や容量の失敗では行番号は `null`。引数の誤りは終了値64。不正なUTF-8のキーは `invalid_key_utf8` を返す。 [数値とテキストのライブラリ](../../stdlib/README.md)・[入出力診断](../../stdlib/README.md#file_status)

整数への変換には標準モジュールの `parse_unsigned_checked` を使う。値を合計に渡せるのは成功の分岐だけで、不正な十進表記と範囲超過では対応する診断を選ぶ。分岐の漏れは構造を確定するときに検査する。 [標準モジュール](../../stdlib/README.md#decimal)

入力に `-` を指定すると標準入力を使う。 `-` という名前のファイルを指定する場合は `./-` を使う。

```sh
printf '{"bytes":40}\n{"bytes":2}\n' | jsonl-sum - bytes
```

## ビルド

[開発版をビルド](../../README.md#開発版の取得とビルド)し、リポジトリのルートで次を実行する。保持した終了値、出力、読み取り先を照合して実行ファイルを生成する。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/stdlib/text.spg.json" "$repo/stdlib/io.spg.json" "$repo/stdlib/numeric.spg.json" \
  "$repo/apps/jsonl-sum/sum.component.json" "$work/"
(
  set -eu
  cd "$work"
  "$repo/target/release/mizume" call sum.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"sum.component.json"}],"output":"jsonl-sum","receipt":"summary"}'
  printf '{"bytes":12}\n{"trace":"start"}\n{"bytes":30}\n' > measurements.jsonl
  ./jsonl-sum measurements.jsonl bytes
)
```

[構造コンポーネントと発行条件](sum.component.json)・[生成した実行ファイルの追加試験](../../benchmarks/files/test_jsonl_sum.py)
