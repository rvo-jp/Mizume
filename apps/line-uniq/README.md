# line-uniq
<!-- authority: unknown -->

同じバイト列の行が連続する区間ごとに、最初の行を残す。LF を区切りとして比較し、残した行は元のバイト列とLFの有無を保つ。連続していない同じ行は残る。

```sh
line-uniq input.bin output.bin
printf 'first\nfirst\nsecond\n' | line-uniq - -
printf ' first \nfirst\nsecond\n' | line-uniq --key trimmed - -
```

`--key exact` が既定値。`--key trimmed` は、先頭と末尾の空白とタブを除いた範囲を、共有の `ascii.trim` で借りて比較する。出力には残した行の空白・タブとバイト列をそのまま使う。

入力と出力の `-` はそれぞれ標準入力と標準出力を指す。`./-` は通常のファイル名。I/Oの上限は入力・出力が各1 GiB、一行がLFを除いて1 MiB。通常ファイルは成功後に置換する。標準出力への送出も入力全体の検査後に始まる。上限や入出力で失敗した場合は、[共通の診断](../../stdlib/README.md#file_status)を標準エラーに出す。

## ビルド

[開発版をビルド](../../README.md#開発版の取得とビルド)した作業ツリーで実行する。発行時に保存済みの終了値、出力、診断、ファイル内容を照合する。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/stdlib/io.spg.json" "$repo/stdlib/text.spg.json" \
   "$repo/apps/line-uniq/uniq.component.json" "$work/"
(
  set -eu
  cd "$work"
  "$repo/target/release/mizume" call uniq.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"uniq.component.json"}],"output":"line-uniq","receipt":"summary"}'
  printf 'red\nred\ngreen\nred\n' | ./line-uniq - -
)
```

[構造と発行条件](uniq.component.json)・[独立した試験](../../benchmarks/files/test_line_uniq.py)・[行の寿命](../../docs/DESIGN.md#一行ずつ借りる読み取り)
