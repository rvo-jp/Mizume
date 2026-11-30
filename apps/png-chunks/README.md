# png-chunks
<!-- authority: agent -->

PNGを最大1 GiBまで順に読み、署名、チャンクの長さと名前、CRC、主要チャンクの順序を検査します。成功時に検査したチャンク総数、IDAT数、最大ペイロード長をJSON一行で出します。

```sh
png-chunks image.png
png-chunks - < image.png
```

IHDRを先頭に要求し、PLTEは一回まででIDATより前、IDATは一個以上かつ連続、IENDはデータなしで最後に要求します。未知のクリティカルチャンクは拒否し、補助チャンクは内容を解釈せずCRCを確認します。画像の復号、画素と圧縮データ、個別チャンクの内容の検証は対象外です。形式エラーは終了値65とエラー名を返します。チャンク番号がある場合は1から数えます。 [検査の仕様と対照](../../docs/studies/PNG_CHUNK_AUDIT.md)

## ビルド

開発版の処理系をビルドし、リポジトリのルートで実行します。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/stdlib/io.spg.json" "$repo/apps/png-chunks/png.component.json" "$work/"
(
  set -eu
  cd "$work"
  "$repo/target/release/mizume" call png.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"png.component.json"}],"output":"png-chunks","receipt":"summary"}'
)
```
