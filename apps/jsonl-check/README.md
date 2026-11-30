# jsonl-check
<!-- authority: unknown -->

行ごとに UTF-8 の JSON 値を一つ読み、正常な行を数える。LF と CRLF を受け付け、最後の行の LF は任意。空のファイルは0件、空行は不正とする。JSON のオブジェクトと配列に加え、文字列、数値、真偽値、`null` も一行の値として受け付ける。先頭の BOM は構文エラーになる。 [JSON Lines の形式](https://jsonlines.org/)・[JSON の文法](https://www.rfc-editor.org/rfc/rfc8259#section-2)

```sh
jsonl-check input.jsonl
jsonl-check -- -name.jsonl
jsonl-check --help
```

正常終了の報告を標準出力へ、不正な入力の報告を標準エラーへ書く。以下は3行目で構文エラーを検出した例。行番号は1始まりで、`records` はその行の前までに完了した件数。正常終了では `error` と `line` が `null` になる。引数の誤りでは使用法を標準エラーへ書く。

```json
{"records":2,"error":"invalid_json","line":3}
```

| 結果 | 終了値 | `error` |
| --- | ---: | --- |
| 検査成功 | 0 | `null` |
| CLI の引数が不正 | 64 | 使用法 |
| JSON の文法違反 | 65 | `invalid_json` |
| 不正な UTF-8 | 65 | `invalid_utf8` |
| オブジェクト・配列の入れ子が64段を超えた | 65 | `nesting_limit` |
| ファイルの1 GiBまたは一行の1 MiBの上限超過 | 65 | `read_limit` |
| 読み取りバッファの確保失敗 | 66 | `resource_exhausted` |
| パスを開けない、通常ファイル以外、読み取り失敗 | 74 | `read_failed` |

読み取り側の失敗では `records` が0、`line` が `null`。各行で UTF-8 を先に検査し、構文の結果を返す。成果物は入力を読み取り専用で開く。構文の検査では、重複したオブジェクトのキーとUTF-16サロゲートの単独エスケープも文法通り受け付ける。数値の有効桁数やオブジェクトの項目など、用途ごとの条件を検査するには値の解釈が必要になる。 [相互運用上の境界](https://www.rfc-editor.org/rfc/rfc8259#section-8.2)・[標準モジュール](../../stdlib/README.md#json)

`INPUT` に `-` を指定すると標準入力を読み取る。たとえば `printf 'null\ntrue\n' | jsonl-check -` で2件を検査できる。通常ファイルと同じ行の上限と診断を使う。 完成した行で不正を検出した場合は、標準入力が閉じる前でも診断を返す。成功の報告は EOF を待つ。

## ビルド

[開発版をビルド](../../README.md#開発版の取得とビルド)し、リポジトリのルートで以下を実行する。`deliver` は構造の組み立て、ネイティブ実行ファイルの生成、保存した終了値・出力・ファイル状態の照合を行う。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/stdlib/text.spg.json" "$repo/stdlib/io.spg.json" "$repo/apps/jsonl-check/checker.component.json" "$work/"
(
  set -eu
  cd "$work"
  "$repo/target/release/mizume" call checker.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"checker.component.json"}],"output":"jsonl-check","receipt":"summary"}'
  printf '{"city":"東京"}\nfalse\n' > input.jsonl
  ./jsonl-check input.jsonl
)
```

[構造コンポーネントと保存条件](checker.component.json)・[独立したパーサとの照合](../../benchmarks/files/test_jsonl_check.py)
