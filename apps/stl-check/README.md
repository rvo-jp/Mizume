# stl-check
<!-- authority: agent -->

バイナリSTLの84バイトのヘッダーを読み、宣言数の50バイトの三角形レコードが続くことを検査します。三角形ごとに12個の浮動小数点値が有限であることを確かめます。入力は最大1 GiB。範囲を順に読み、全体の検査が成功したときに件数をJSON一行で出します。

```sh
stl-check model.stl
stl-check - < model.stl
```

宣言数とレコードが合わない場合、途中で切断されている場合、非有限値がある場合は終了値65です。レコードや値の位置がある診断はどちらも1から数えます。標準入力では、各レコードが揃った時点かEOFで検査します。余分なデータがレコードより短い場合はEOFで拒否します。属性の用途、面の接続や印刷可能性は利用側で扱います。 [形式と検査の検証](../../docs/studies/BINARY_STL_VALIDATION.md)

## ビルド

開発版の処理系をビルドし、リポジトリのルートで実行します。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/stdlib/io.spg.json" "$repo/stdlib/mesh.spg.json" "$repo/apps/stl-check/stl.component.json" "$work/"
(
  cd "$work"
  "$repo/target/release/mizume" call stl.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"stl.component.json"}],"output":"stl-check","receipt":"summary"}'
)
```
