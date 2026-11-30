# wav-layout
<!-- authority: agent -->

PCM WAVEのファイルを順に読み、RIFFの範囲、チャンクの長さ、奇数長のゼロパディング、音声形式とフレーム数を検査します。結果はチャンネル数、サンプルレート、ビット数、ブロック幅、フレーム数、チャンク数のJSONです。

```sh
wav-layout source.wav
wav-layout - < source.wav
```

対象は1 GiBまでの整数PCMのRIFF/WAVEです。1個の `fmt ` が1個の `data` より前にあり、8、16、24、32ビットのいずれかを含むことを求めます。PCMタグ1の `fmt ` は先頭16バイトを検査し、残りを読み捨てます。PCMデータと他のチャンクも読み捨て、宣言範囲が読み取れたことを確認します。RF64、RIFX、圧縮音声、拡張PCMと、入れ子のLIST内の解釈は対象外です。形式エラーは終了値65、診断は標準エラーのJSONで返します。 [形式・測定](../../docs/studies/WAVE_FRAMING.md)

## ビルド

開発版の処理系をビルドし、リポジトリのルートで実行します。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/stdlib/io.spg.json" "$repo/apps/wav-layout/wave.component.json" "$work/"
(
  set -eu
  cd "$work"
  "$repo/target/release/mizume" call wave.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"wave.component.json"}],"output":"wav-layout","receipt":"summary"}'
)
```
