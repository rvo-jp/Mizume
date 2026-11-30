# line-slice
<!-- authority: unknown -->

入力の先頭から `SKIP` 行を飛ばし、続く最大 `COUNT` 行をそのまま書き出す。空行も数え、行のバイトとLFの有無は入力に従う。範囲が入力の末尾を越えたら該当する行だけを出力する。`COUNT` が0なら空を出力する。

```sh
line-slice incoming.log selected.log 1000 250
printf 'one\ntwo\nthree' | line-slice - - 1 2
```

二つの数値は0から `18446744073709551615` までのASCII十進整数。先頭の0を許す。数値の誤りはファイルを開く前に終了値64と使用法を返す。入力は1 GiB、一行は1 MiBまで。選んだ行以外もこの上限で検査し、全入力の処理が成功したときに宛先を置換するか、標準出力へ送る。 `-` は標準入力または標準出力。 [標準の数値変換](../../stdlib/README.md#decimal)・[入出力の診断](../../stdlib/README.md#file_status)

## ビルド

[開発版をビルド](../../README.md#開発版の取得とビルド)し、リポジトリのルートから次を実行する。保存した終了値と入出力を照合して実行ファイルを発行する。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo"/stdlib/{numeric,io}.spg.json "$repo/apps/line-slice/slice.component.json" "$work/"
(
  set -eu
  cd "$work"
  "$repo/target/release/mizume" call slice.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"slice.component.json"}],"output":"line-slice","receipt":"summary"}'
  printf 'one\ntwo\nthree' | ./line-slice - - 1 2
)
```

[アプリの構造と保存条件](slice.component.json)・[実行入口で型を作る操作](../../docs/PROTOCOL.md#ヘルプと名前付きオプションを持つ実行入口)・[ネイティブ照合](../../benchmarks/files/test_line_slice.py)
