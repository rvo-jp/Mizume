# wav-layout
<!-- authority: agent -->

PCM WAVEのファイルを順に読み、RIFFの範囲、チャンクの長さ、奇数長のゼロパディング、音声形式とフレーム数を検査します。結果はチャンネル数、サンプルレート、ビット数、ブロック幅、フレーム数、チャンク数のJSONです。

```sh
wav-layout source.wav
wav-layout - < source.wav
wav-layout --mode peak source.wav
```

対象は1 GiBまでの整数PCMのRIFF/WAVEです。1個の `fmt ` が1個の `data` より前にあり、8、16、24、32ビットのいずれかを含むことを求めます。PCMタグ1の `fmt ` は先頭16バイトを検査し、残りを読み捨てます。拡張PCMはPCMサブタイプで、有効ビット数と格納幅が等しいものを扱います。拡張部の長さとGUIDを検査します。チャンネルマスクは集計に使わず、スピーカー配置やチャンネル数との対応は検査範囲外です。レイアウト表示ではPCMデータと他のチャンクも読み捨て、宣言範囲が読み取れたことを確認します。RF64、RIFX、圧縮音声、格納幅より有効ビット数が少ない拡張PCMと、入れ子のLIST内の解釈は対象外です。形式エラーは終了値65、診断は標準エラーのJSONで返します。 [形式・測定](../../docs/studies/WAVE_FRAMING.md)

`--mode peak` は整数PCMの全チャンネルを読み、無音値からの差の絶対値の最大を `{"peak":32768}` のように返します。8ビットの中心は128、16・24・32ビットの中心は0です。32ビットの最小サンプルは絶対値2,147,483,648として扱います。成功時は、宣言範囲とEOFを検査し終えた時点で一行を返します。空の `data` の結果は0です。サンプルを最大8196バイトずつ借り、一回の走査で集計します。既定値の `--mode layout` は従来のメタデータを返します。

## ビルド

開発版の処理系をビルドし、リポジトリのルートで実行します。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/stdlib/io.spg.json" "$repo/stdlib/pcm.spg.json" "$repo/apps/wav-layout/wave.component.json" "$work/"
(
  set -eu
  cd "$work"
  "$repo/target/release/mizume" call wave.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"wave.component.json"}],"output":"wav-layout","receipt":"summary"}'
)
```
