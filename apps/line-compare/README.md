# line-compare
<!-- authority: unknown -->

二つの入力をLF区切りの行として順番に照合し、一致した行、異なる行、片側にだけある行の件数と、最初に異なる位置を返す。ファイルの先頭から同じ位置を比較する。行の追加や削除後も比較位置はずれたままなので、位置ごとに対応するログ・ファイルの検査に使う。

```sh
line-compare before.bin after.bin
cat before.bin | line-compare - after.bin
```

片側の引数を `-` にするとパイプから読める。両方を `-` にすると、入力を消費せずに失敗する。`./-` は通常のファイル名。各行のバイト列と末尾のLFを照合する。CRやNULは行に含まれる普通のバイトで、文字コードによる変換はしない。終端のLFがある空行と、対応する行が存在しない場合を区別する。

```json
{"matched":2,"changed":1,"left_only":0,"right_only":0,"first_difference":2}
```

最初に異なる位置は1始まり。一致した場合は `first_difference` が `null`。一致は終了値0、差があれば1。引数の誤りは64。各入力は1 GiB、行はLFを除いて1 MiBまで。上限の超過と入出力の失敗では集計を破棄し、標準エラーに `{"error":"limit_reached"}` などを返す。 [入出力診断](../../stdlib/README.md#file_status)

## ビルド

[開発版のビルド](../../README.md#開発版の取得とビルド)後、リポジトリのルートから実行する。保存した終了値、標準出力・標準エラー、ファイル状態を検査してから実行ファイルを配置する。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/stdlib/io.spg.json" "$repo/apps/line-compare/compare.component.json" "$work/"
(
  set -eu
  cd "$work"
  "$repo/target/release/mizume" call compare.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"compare.component.json"}],"output":"line-compare","receipt":"summary"}'
  printf 'ready\nacquired\n' > events
  ./line-compare events events
)
```

[二つの入力を借りる操作](../../docs/PROTOCOL.md#二つのファイルの行を借りる)・[構造と発行条件](compare.component.json)・[独立した照合](../../benchmarks/files/test_line_compare.py)
