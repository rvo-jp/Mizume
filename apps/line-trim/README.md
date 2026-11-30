# line-trim
<!-- authority: unknown -->

LF で区切った各行の先頭と末尾から ASCII の空白（0x20）とタブ（0x09）を除く。行の中にある空白、NUL、CR、その他のバイトは残す。入力にあった LF を保ち、末尾に LF を追加しない。UTF-8 である必要はない。

```sh
line-trim incoming.log clean.log
printf '  first \t\n\tsecond\n' | line-trim - -
```

`-` は標準入力または標準出力を表す。文字どおりのファイル名には `./-` を指定する。入力は1 GiB、一行は1 MiBまで。通常ファイルは全入力の処理に成功した後に置換する。パイプへ出力する場合も、全入力の検査が終わるまでデータを一時ファイルに保持する。引数が不正なら終了値64と使用法を、上限超過・容量確保の失敗・入出力の失敗なら65・66・74と標準エラーへのJSON診断を返す。 [入出力診断](../../stdlib/README.md#file_status)

## ビルド

[開発版をビルド](../../README.md#開発版の取得とビルド)し、リポジトリのルートから実行する。保存した終了値、出力、変更後のファイルを照合して実行ファイルを発行する。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo"/stdlib/{text,io}.spg.json "$repo/apps/line-trim/trim.component.json" "$work/"
(
  set -eu
  cd "$work"
  "$repo/target/release/mizume" call trim.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"trim.component.json"}],"output":"line-trim","receipt":"summary"}'
  printf '  first \t\n\tsecond\n' | ./line-trim - -
)
```

[アプリの構造と保存条件](trim.component.json)・[標準ライブラリの借用契約](../../stdlib/README.md#ascii)・[境界と差分の検証](../../benchmarks/files/test_line_trim.py)
