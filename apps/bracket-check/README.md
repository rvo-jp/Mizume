# bracket-check
<!-- authority: unknown -->

各行で `()`、`[]`、`{}` の対応を調べる。括弧以外のバイトは読み飛ばす。一行が一つの入力単位で、括弧を次の行へ持ち越さない。空行を数え、LF がない最後の行も検査する。

```sh
bracket-check input.txt
printf 'a(b[c])\n\n' | bracket-check -
```

成功時は処理した行数と `"error":null` を標準出力に返す。形式エラーでは最初の行で読み取りを止め、終了値65と診断を標準エラーに返す。行番号は1始まり、`byte` と `opening_byte` は行内のバイト位置で0始まり。EOF や LF に達して括弧が開いたままなら、`byte` はその行の長さで、最後に開いた括弧の位置と種類を添える。対応する開き括弧がなければ `opening_byte` と `expected` は `null`。

```json
{"error":"mismatched_close","line":2,"byte":4,"opening_byte":2,"expected":"square"}
```

`-` は標準入力。入力全体の上限は1 GiB、一行は1 MiB、括弧の入れ子は64段まで。入出力や入力容量の失敗では `line` を `null` にする。引用符なども通常のバイトとして扱う。 [括弧検査の公開関数](../../stdlib/README.md#brackets)・[入出力診断](../../stdlib/README.md#file_status)

## ビルド

[開発版をビルド](../../README.md#開発版の取得とビルド)し、リポジトリのルートで実行する。保存した終了値と入出力を検証して実行ファイルを発行する。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo"/stdlib/{text,io}.spg.json "$repo/apps/bracket-check/checker.component.json" "$work/"
(
  set -eu
  cd "$work"
  "$repo/target/release/mizume" call brackets.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"checker.component.json"}],"output":"bracket-check","receipt":"summary"}'
  printf 'a(b[c])\n\n' | ./bracket-check -
)
```

[アプリの構造と保存条件](checker.component.json)・[独立した判定との照合](../../benchmarks/files/test_bracket_check.py)
