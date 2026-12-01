# wav-wrap
<!-- authority: agent -->

生のPCMから、指定したチャンネル数、サンプルレート、ビット幅を持つリトルエンディアンのRIFF/WAVEを生成する。PCMは一回の読み取りで移し、入力が奇数バイトなら末尾にゼロを1バイト加える。

```sh
wav-wrap microphone.pcm microphone.wav 2 44100 16 176400
pcm-producer | wav-wrap - microphone.wav 2 44100 16 176400
```

整数PCMのモノラルとステレオを扱う。8ビットは符号なし、16・24・32ビットは符号付きで、ステレオは左右を交互に並べる。最後の引数には生成元が記録したPCMのバイト数を指定する。サンプルレートは1以上の整数で、1秒あたりのバイト数を符号なし32ビットに収める。入出力は通常ファイルで、入力に限り `-` で標準入力も使える。入力は1 GiBから44バイトを引いた長さまで。ヘッダーと必要なパディングを含む出力は1 GiB以内になる。

申告長がフレームの整数倍でなければ `partial_frame`、実際の長さが申告長と異なれば `input_size_mismatch` を標準エラーに返す。形式引数または申告長の上限が不正なら `invalid_pcm_format`、読み取りの上限を超える場合は `limit_reached`。いずれも終了値65。入出力の失敗は74、使用法の誤りは64。正常なEOFと出力の完了を確認してから宛先を置き換える。同じ名前を入出力に使う場合も、失敗時は以前の内容を維持する。 [サイズと確定の規則](../../docs/PROTOCOL.md#検査したバイトをそのまま保存する)

## ビルド

[開発版](../../README.md#開発版の取得とビルド)の処理系を用意し、リポジトリのルートで実行する。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/stdlib/io.spg.json" "$repo/stdlib/numeric.spg.json" "$repo/stdlib/pcm.spg.json" \
   "$repo/apps/wav-wrap/wrap.component.json" "$work/"
(
  set -eu
  cd "$work"
  "$repo/target/release/mizume" call wrap.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"wrap.component.json"}],"output":"wav-wrap","receipt":"summary"}'
)
```

[構造と発行前の条件](wrap.component.json)・[独立デコーダーによる照合](../../benchmarks/files/test_wav_wrap.py)
