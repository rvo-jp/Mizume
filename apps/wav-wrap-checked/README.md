# wav-wrap-checked
<!-- authority: agent -->

生PCMから16ビット、ステレオ、44.1 kHzのRIFF/WAVEを作る。発行前に、実際に書き上げた候補の形式、独立に指定したPCMとの全サンプルの一致、ピークの上限を確認する。合格したときだけ `OUTPUT` を置き換える。 [生成処理](../wav-wrap/README.md)・[照合処理](../wav-source-audit/README.md)

```sh
work=$(mktemp -d)
cargo xtask app build wav-wrap-checked "$work/bin"
"$work/bin/wav-wrap-checked" recording.pcm approved.pcm recording.wav 32768
```

独立に承認したPCMを `APPROVED_PCM` に指定し、生成する入力とともに通常ファイルで渡す。ステレオの左右を交互に並べる。ピークは整数サンプルの絶対値の最大で、上限と等しい値を許可する。候補は1 GiB以内。入力と承認PCMを保護し、出力先に指定されたリンクや特殊ファイルを拒否する。

成功時の標準出力は空。候補のPCMが異なる場合は `source_mismatch`、ピークを超える場合は `peak_exceeded`、出力形式が異なる場合は `wave_geometry_mismatch` を標準エラーへ返し、既存の出力を維持する。生成や入出力の失敗は元の診断を返す。 [発行条件と保存した動作例](checked.component.json)・[候補の読取りの意味](../../docs/reference/FILE_IO.md#検査してから候補を発行する)
