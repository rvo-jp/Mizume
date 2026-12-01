# wav-wrap
<!-- authority: agent -->

生のPCMをファイルから読み、指定したチャンネル数、サンプルレート、ビット幅を持つリトルエンディアンのRIFF/WAVEに包装する。PCMのバイトはそのまま保存し、データが奇数バイトなら末尾にゼロを1バイト加える。

```sh
wav-wrap microphone.pcm microphone.wav 2 44100 16
```

整数PCMのモノラルとステレオを扱う。8ビットは符号なし、16・24・32ビットは符号付きで、ステレオは左右を交互に並べる。入力と出力は名前付きの通常ファイルとする。サンプルレートは1以上の整数で、1秒あたりのバイト数は符号なし32ビットに収める。入力は8 MiBから44バイトを引いた長さまで。ヘッダーと必要なパディングを含む出力は8 MiB以内になる。

未完成のフレームは終了値65と標準エラーの `{"error":"partial_frame"}`、形式引数の範囲外は65と `{"error":"invalid_pcm_format"}` を返す。入力長の超過は65、入出力の失敗は74。入力全体を取得し、ヘッダーとPCMを組み立て、書込みが成功してから宛先を置換する。同じ名前を入出力に使う場合も、失敗時は以前の内容を維持する。

## ビルド

[開発版](../../README.md#開発版の取得とビルド)の処理系を用意し、リポジトリのルートで実行する。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/stdlib/numeric.spg.json" "$repo/apps/wav-wrap/wrap.component.json" "$work/"
(
  set -eu
  cd "$work"
  "$repo/target/release/mizume" call wrap.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"wrap.component.json"}],"output":"wav-wrap","receipt":"summary"}'
)
```

[構造と発行前の条件](wrap.component.json)・[独立デコーダーによる照合](../../benchmarks/files/test_wav_wrap.py)
