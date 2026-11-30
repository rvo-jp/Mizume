# csv-redact
<!-- authority: unknown -->

CSV のヘッダーで列名を探し、各データレコードのその列を空の引用フィールド `""` に置換する。ヘッダー、指定列以外のフィールドとその引用内の改行、レコード末尾のLF・CRLF、末尾区切りの有無を保つ。入力はUTF-8で、先頭のBOMを許す。引用した列名の `""` は一つの引用符として比較する。 [CSVの引用とレコード](https://www.rfc-editor.org/rfc/rfc4180#section-2)

```sh
csv-redact contacts.csv redacted.csv email
csv-redact -- contacts.csv redacted.csv '-name'
csv-redact --help
```

成功時は標準出力に `{"masked":12}` の形式でデータレコード数を返す。ヘッダーだけのファイルは許す。空のファイル、指定列の欠落・重複、列数の不一致、不正な引用やUTF-8を拒否する。診断の `record` はヘッダーを1として数える。引用された値の中に物理改行があっても、レコード番号は一つだけ増える。

```json
{"error":"inconsistent_column_count","record":3}
```

入力・出力は各1 GiB、引用内の改行を含む論理レコードは1 MiBまで。検査してから宛先を置換し、処理中の失敗では既存の宛先を保つ。入力と同じパスを指定できる。容量・入出力の失敗や空のファイルでは `record` は `null`。引数の誤りやUTF-8として無効な列名は終了値64。 [共有する診断](../../stdlib/README.md#csv_records)・[入出力の診断](../../stdlib/README.md#file_status)

`INPUT` に `-` を指定すると標準入力を使う。例えば `cat contacts.csv | csv-redact - redacted.csv email` で、引用内の改行を含む入力を検査してから宛先を置換する。 実際に `-` という名前のファイルを読む場合は `./-` を指定する。

`OUTPUT` に `-` を指定すると、読み取りと検査がすべて成功した後に、変換したデータだけを標準出力へ送る。件数の報告は通常ファイルへ書き出す場合に行う。出力ファイル名が `-` の場合は `./-` を使う。

```sh
printf 'id,email\n1,reader@example.test\n' | csv-redact - - email
```

## ビルド

[開発版のビルド](../../README.md#開発版の取得とビルド)後、リポジトリのルートから次を実行する。保存した終了値・診断・ファイルの状態を照合して実行ファイルを生成する。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/stdlib/text.spg.json" "$repo/stdlib/io.spg.json" "$repo/apps/csv-redact/redact.component.json" "$work/"
(
  set -eu
  cd "$work"
  "$repo/target/release/mizume" call redact.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"redact.component.json"}],"output":"csv-redact","receipt":"summary"}'
  printf 'id,email,notes\r\n1,reader@example.test,"two\r\nlines"\r\n' > contacts.csv
  ./csv-redact contacts.csv redacted.csv email
  cat redacted.csv
)
```

[構造コンポーネントと発行条件](redact.component.json)・[独立したCSVパーサとの比較](../../benchmarks/files/test_csv_redact.py)
