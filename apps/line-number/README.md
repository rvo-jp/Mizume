# line-number
<!-- authority: unknown -->

行番号は [読み取り操作が渡す値](../../docs/PROTOCOL.md#一行ずつ借りる)を使う。

入力の各行に、1から始まる十進の行番号とタブを付ける。空行も数える。元の行のバイトとLFを保ち、末尾にLFを追加しない。UTF-8 である必要はない。

```sh
line-number incoming.log numbered.log
printf 'first\n\nlast' | line-number - -
```

`-` は標準入力または標準出力、`./-` は文字どおりのファイル名。入力は1 GiB、一行は1 MiB、出力は4 GiBまで。全入力の処理が成功した後で宛先を置換するか、標準出力へ送る。引数が不正なら終了値64と使用法を、上限超過・容量確保の失敗・入出力の失敗なら65・66・74と標準エラーへのJSON診断を返す。 [入出力診断](../../stdlib/README.md#file_status)

## ビルド

[開発版をビルド](../../README.md#開発版の取得とビルド)し、リポジトリのルートから実行する。保存した終了値、出力、変更後のファイルを照合して実行ファイルを発行する。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/stdlib/io.spg.json" "$repo/apps/line-number/number.component.json" "$work/"
(
  set -eu
  cd "$work"
  "$repo/target/release/mizume" call number.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"number.component.json"}],"output":"line-number","receipt":"summary"}'
  printf 'first\n\nlast' | ./line-number - -
)
```

[アプリの構造と保存条件](number.component.json)・[行の出力を組み立てる操作](../../docs/PROTOCOL.md#読み取りと同時に行を選ぶ)・[ネイティブ照合](../../benchmarks/files/test_line_number.py)
