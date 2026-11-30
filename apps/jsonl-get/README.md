# jsonl-get
<!-- authority: unknown -->

JSON Lines の各行から、指定した名前を持つ最上位オブジェクトのメンバーを取り出す。取り出した値は入力にあった数字の表記、文字列のエスケープ、配列・オブジェクト内部の空白を保つ。値の外側の空白は除き、入力行がLFで終わっていた場合は値の後ろにLFを付ける。

```sh
jsonl-get events.jsonl readings.jsonl reading
jsonl-get -- events.jsonl readings.jsonl '-name'
jsonl-get --help
```

比較する名前は、JSONのエスケープを解いた値とキー引数の UTF-8 バイトが同じ場合に一致する。たとえば `"a\u0062"` と `"ab"` は同じ名前。一つの行に一致する最上位の名前が複数あれば、その行は省く。指定名がない行、最上位がオブジェクト以外の行、不正な文法や UTF-8 の行、入れ子が64段を超えた行も省く。単独のサロゲートエスケープを含む名前は UTF-8 の引数に一致しない。 [JSON の文字列の比較](https://www.rfc-editor.org/rfc/rfc8259#section-8.3)・[標準モジュール](../../stdlib/README.md#json)

処理が完了すると宛先を確定し、件数を標準出力へ返す。上限は入力・出力それぞれ1 GiBと一行1 MiB。上限超過・領域確保・ファイル操作の失敗は終了値65、66、74で、診断を標準エラーへ返し、元の宛先を保持する。引数の誤りは終了値64と使用法を返す。 [入出力診断](../../stdlib/README.md#file_status)

```json
{"extracted":2,"skipped":1,"error":null}
```

入力に `-` を指定すると標準入力を使う。 出力に `-` を指定すると、すべての入力を処理した後に抽出した値だけを標準出力へ送る。 件数は通常ファイルへ出力する場合に報告する。 `-` という名前のファイルを指定する場合は `./-` を使う。

```sh
printf '{"reading":42}\n' | jsonl-get - - reading
```

## ビルド

[開発版をビルド](../../README.md#開発版の取得とビルド)し、リポジトリのルートで次を実行する。構造を組み立ててネイティブ実行ファイルを生成し、保存した終了値、出力、ファイル状態を照合する。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/stdlib/text.spg.json" "$repo/stdlib/io.spg.json" "$repo/apps/jsonl-get/get.component.json" "$work/"
(
  set -eu
  cd "$work"
  "$repo/target/release/mizume" call get.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"get.component.json"}],"output":"jsonl-get","receipt":"summary"}'
  printf '{"reading":1.00e+03}\n{"other":4}\n{"reading":[1, 2]}\n' > events.jsonl
  ./jsonl-get events.jsonl readings.jsonl reading
  cat readings.jsonl
)
```

[構造コンポーネントと発行条件](get.component.json)・[独立したJSONパーサとの照合](../../benchmarks/files/test_jsonl_get.py)
