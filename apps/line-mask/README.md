# line-mask
<!-- authority: unknown -->

入力をLF区切りの行に分け、別のファイルにあるマスクを同じ順序で適用する。マスク行の `1` は入力行を書き出し、`0` は省く。入力のバイト列と各行の末尾のLFをそのまま保つ。

```sh
printf 'one\ntwo\nthree\n' > input
printf '1\n0\n1\n' > mask
line-mask input mask selected
```

成功時は終了値0を返し、上の例では `selected` に `one` と `three` が入り、標準出力に `{"kept":2,"rows":3}` を書く。マスクの改行はLFまたはCRLF。最後の `0` と `1` はLFを省略できる。空のマスク行、空白が付いた指定、`0` と `1` 以外の値を拒否する。入力とマスクの行数は一致する必要がある。

出力は両入力を処理し終えてから置き換える。出力に入力と同じパスを使える。マスクに不備がある場合は終了値65と先頭を1とした行番号を返し、既存の出力を保つ。

```json
{"error":"mask_too_short","line":3}
```

入力・マスク・出力は各1 GiBまで、一行はLFを除いて1 MiBまで。容量超過や入出力の失敗は行番号を `null` として報告する。引数の誤りは終了値64。 [入出力診断](../../stdlib/README.md#file_status)

入力のどちらか一方に `-` を指定すると標準入力を使う。両方で指定すると終了値74を返す。出力に `-` を指定した場合は、両入力の処理が成功した後に結果の行だけを標準出力へ送る。通常ファイルへの出力では件数を報告する。`-` という名前のファイルには `./-` を使う。

```sh
printf '1\n0\n1\n' | line-mask input - -
```

## ビルド

[開発版のビルド](../../README.md#開発版の取得とビルド)後、リポジトリのルートで次を実行する。保存した終了値、標準出力、診断、ファイル状態を照合してから実行ファイルを配置する。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/stdlib/io.spg.json" "$repo/apps/line-mask/mask.component.json" "$work/"
(
  set -eu
  cd "$work"
  "$repo/target/release/mizume" call mask.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"mask.component.json"}],"output":"line-mask","receipt":"summary"}'
  printf 'one\ntwo\nthree\n' > input
  printf '1\n0\n1\n' > mask
  ./line-mask input mask selected
  cat selected
)
```

[構造と発行条件](mask.component.json)・[生成した実行ファイルの追加試験](../../benchmarks/files/test_line_mask.py)
