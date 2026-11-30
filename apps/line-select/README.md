# line-select
<!-- authority: unknown -->

ファイルから、指定したバイト列で始まる行を取り出す。`--match whole` を指定すると、行の内容全体が指定したバイト列に一致する行を取り出す。判定には LF を含めず、CR は行のバイトとして扱う。選んだ行は入力と同じ順序で、元のバイトと末尾の改行を保って書き出す。空のパターンは接頭部モードですべての行に一致し、全体モードでは内容が空の行に一致する。

```sh
line-select incoming.log filtered.log 'error '
line-select --match whole records.txt selected.txt '東京'
line-select -- incoming.log filtered.log '-prefix'
```

検索文字列の引数は OS から受け取ったバイトを借りる。入力ファイルには不正なUTF-8やNULを含められる。ファイルの上限は1 GiB、一行の上限は1 MiB。終了値0では標準出力へ件数を報告する。上限超過、領域確保の失敗、読み書きの失敗では終了値65、66、74と診断を標準エラーへ返し、以前の出力を保持する。引数の誤りでは終了値64と使用法を返す。 [入出力診断の名前](../../stdlib/README.md#file_status)

```json
{"matched":3,"skipped":1,"error":null}
```

入力に `-` を指定すると標準入力を使う。 出力に `-` を指定すると、すべての入力を処理した後に一致した行だけを標準出力へ送る。 件数は通常ファイルへ出力する場合に報告する。 `-` という名前のファイルを指定する場合は `./-` を使う。

```sh
printf 'ok\nerror disk\n' | line-select - - 'error '
```

## ビルド

[開発版をビルド](../../README.md#開発版の取得とビルド)し、リポジトリのルートで次を実行する。保存した終了値・出力・宛先の内容を照合して、実行ファイルを発行する。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/stdlib/io.spg.json" "$repo/apps/line-select/select.component.json" "$work/"
(
  set -eu
  cd "$work"
  "$repo/target/release/mizume" call select.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"select.component.json"}],"output":"line-select","receipt":"summary"}'
  printf 'info ready\nerror disk full\n' > incoming.log
  ./line-select incoming.log filtered.log 'error '
  cat filtered.log
)
```

[構造コンポーネントと保存条件](select.component.json)・[ネイティブ引数の照合](../../benchmarks/files/test_line_select.py)
