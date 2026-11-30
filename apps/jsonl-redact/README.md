# jsonl-redact
<!-- authority: unknown -->

JSON Lines の各行で、指定した名前を持つ最上位オブジェクトの値を `null` に置換する。キーのエスケープ表記、値の外側の空白、他の項目、LF・CRLF、末尾のLFの有無を保つ。指定名が存在しないオブジェクトは元のまま出力する。

```sh
jsonl-redact events.jsonl redacted.jsonl email
jsonl-redact -- events.jsonl redacted.jsonl '-name'
jsonl-redact --help
```

キーは妥当な UTF-8 を要求し、JSON のエスケープを解いた名前と比較する。空のキーも指定できる。OSの引数にNULを含めることはできない。置換対象は最上位に限定されるため、入れ子の同名の項目や異なる綴りはそのまま残る。置換した値がすでに `null` の場合も `masked` に数える。 [キーの比較規則](../jsonl-get/README.md)・[テキスト標準モジュール](../../stdlib/README.md)

すべての行を検査してから宛先に置換する。開始時点の入力と同じパスを宛先にできる。不正な文書、最上位がオブジェクト以外の行、指定名の重複がある行では終了値65を返し、既存の宛先を保つ。その場合の診断には、先頭を1とした行番号を含める。

```json
{"error":"duplicate","line":2}
```

成功時の標準出力は次の形式になる。

```json
{"masked":2,"rows":3}
```

上限は入力・出力それぞれ1 GiB、一行1 MiB、JSONの入れ子64段。入力・出力の容量超過、領域確保、ファイル操作の失敗は、既存の宛先を保ち、標準エラーに行番号が `null` の診断を返す。引数の誤りは終了値64。キーが不正な UTF-8 ならファイルを開く前に `invalid_key_utf8` を返す。件数の報告は宛先の置換後に書く。 [入出力診断](../../stdlib/README.md#file_status)

`INPUT` に `-` を指定すると標準入力を使う。例えば `cat events.jsonl | jsonl-redact - redacted.jsonl email` で、読み取ったデータを検査してから宛先を置換する。 実際に `-` という名前のファイルを読む場合は `./-` を指定する。

`OUTPUT` に `-` を指定すると、読み取りと検査がすべて成功した後に、変換したデータだけを標準出力へ送る。件数の報告は通常ファイルへ書き出す場合に行う。出力ファイル名が `-` の場合は `./-` を使う。

```sh
printf '{"email":"reader@example.test"}\n' | jsonl-redact - - email
```

## ビルド

[開発版のビルド](../../README.md#開発版の取得とビルド)後、リポジトリのルートから構造コンポーネントを発行する。保存した終了値、出力、ファイル状態を照合してから実行ファイルを配置する。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/stdlib/text.spg.json" "$repo/stdlib/io.spg.json" "$repo/apps/jsonl-redact/redact.component.json" "$work/"
(
  set -eu
  cd "$work"
  "$repo/target/release/mizume" call redact.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"redact.component.json"}],"output":"jsonl-redact","receipt":"summary"}'
  printf '{"type":"signup","email":"reader@example.test"}\n{"type":"upgrade"}\n' > events.jsonl
  ./jsonl-redact events.jsonl redacted.jsonl email
  cat redacted.jsonl
)
```

[アプリの構造と発行条件](redact.component.json)・[生成した実行ファイルの追加試験](../../benchmarks/files/test_jsonl_redact.py)
