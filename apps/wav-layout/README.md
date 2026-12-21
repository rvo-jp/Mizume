# wav-layout
<!-- authority: agent -->

PCM WAVEのファイルを順に読み、RIFFの範囲、チャンクの長さ、奇数長のゼロパディング、音声形式とフレーム数を検査します。結果はチャンネル数、サンプルレート、ビット数、ブロック幅、フレーム数、チャンク数のJSONです。

```sh
wav-layout source.wav
wav-layout - < source.wav
wav-layout --mode peak source.wav
wav-layout --mode speakers source.wav
wav-layout --mode combined source.wav
```

対象は1 GiBまでの整数PCMのRIFF/WAVEです。1個の `fmt ` が1個の `data` より前にあり、8、16、24、32ビットのいずれかを含むことを求めます。PCMタグ1の `fmt ` は先頭16バイトを検査し、残りを読み捨てます。拡張PCMはPCMサブタイプで、有効ビット数と格納幅が等しいものを扱います。拡張部の長さとGUIDを検査します。レイアウト表示ではPCMデータと他のチャンクも読み捨て、宣言範囲が読み取れたことを確認します。RF64、RIFX、圧縮音声、格納幅より有効ビット数が少ない拡張PCMと、入れ子のLIST内の解釈は対象外です。形式エラーは終了値65、診断は標準エラーのJSONで返します。 [形式・測定](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/WAVE_FRAMING.md)

`--mode peak` は整数PCMの全チャンネルを読み、無音値からの差の絶対値の最大を `{"peak":32768}` のように返します。8ビットの中心は128、16・24・32ビットの中心は0です。32ビットの最小サンプルは絶対値2,147,483,648として扱います。成功時は、宣言範囲とEOFを検査し終えた時点で一行を返します。空の `data` の結果は0です。サンプルを最大8196バイトずつ借り、一回の走査で集計します。既定値の `--mode layout` は従来のメタデータを返します。

`--mode speakers` は拡張PCMの6チャンネルに対して、後方スピーカーを指定するマスクを `{"layout":"rear"}`、側方スピーカーを指定するマスクを `{"layout":"side"}` と表示します。通常PCM、6チャンネル以外、ゼロや未対応のマスクは `{"layout":"unspecified"}` を返します。出力はヘッダーに記録された配置です。RIFFとPCMの検査をすべて通り、EOFに到達した時点で一行を返します。 [標準モジュール](../../mizume/stdlib/README.md#wave_speakers)

`--mode combined` は、既定のレイアウト項目に `peak` とスピーカーの `layout` を加えた JSON 一行を返します。一回の走査で同じ WAVE を検査・集計し、最後まで正常に読めた場合に結果を出します。

生成元のPCMと内容を照合する場合は、同じ解析器を使う `wav-source-audit` が同じ項目を返します。 [PCMとの照合](../wav-source-audit/README.md)

## ビルド

開発版の処理系をビルドし、リポジトリのルートで実行します。

```sh
work="$(mktemp -d)"
cargo xtask app build wav-layout "$work/bin"
```
