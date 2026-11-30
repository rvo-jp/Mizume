# utf8-check
<!-- authority: unknown -->

ファイルが UTF-8 として妥当かを検査し、Unicode スカラー値を数える。ファイルは128 KiBずつ読み、上限は1 GiB。不正な継続バイトを見つけた時点で読み取りを終える。BOM と NUL はそれぞれ1スカラーとして数える。 [UTF-8 のバイト文法](https://www.rfc-editor.org/rfc/rfc3629#section-4)

```sh
utf8-check input.txt
utf8-check -- -name.txt
utf8-check --help
```

終了値0では次の形式の JSON を標準出力に返す。引数に誤りがあれば終了値64と使用法を標準エラーに返す。

```json
{"scalars":2,"error":null,"byte":null}
```

無効な入力は終了値65と JSON を標準エラーに返す。`scalars` は誤りの前に完了したスカラーの数。途中で終わった場合は `truncated_utf8` と EOF の位置、不正なバイトでは `invalid_utf8` とその位置を示す。位置は0始まり。読み取りに失敗した場合は `scalars` が0、`byte` が `null` になる。

| 読み取りの失敗 | 終了値 | `error` |
| --- | ---: | --- |
| 上限超過 | 65 | `read_limit` |
| 入力バッファを確保できない | 66 | `resource_exhausted` |
| 開けないパス、通常ファイル以外、読み取り失敗 | 74 | `read_failed` |

`INPUT` に `-` を指定すると標準入力から読み取る。不正なバイトが確定すると入力が開いていても診断を返す。途中までのUTF-8シーケンスは、入力が終わった時点で不完全と判定する。名前が `-` のファイルには `./-` を使う。

## ビルド

[開発版をビルド](../../README.md#開発版の取得とビルド)し、リポジトリのルートで実行する。成功と失敗の終了値、標準出力と標準エラーが保存済みの条件に一致した実行ファイルを発行する。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/stdlib/text.spg.json" "$repo/stdlib/io.spg.json" "$repo/apps/utf8-check/checker.component.json" "$work/"
(
  set -eu
  cd "$work"
  "$repo/target/release/mizume" call checker.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"checker.component.json"}],"output":"utf8-check","receipt":"summary"}'
  printf '東京' > input.txt
  ./utf8-check input.txt
)
```

スカラーの計数とバイト位置は [`utf8` 標準モジュール](../../stdlib/README.md#utf8)が返す。区切り形式の検査でも同じ文字コードの遷移を使う。 [構造コンポーネント](checker.component.json)
