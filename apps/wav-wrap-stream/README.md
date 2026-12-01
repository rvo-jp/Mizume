# wav-wrap-stream
<!-- authority: agent -->

研究版。`wav-wrap-stream` は、入力の長さが事前に分からない生PCMからRIFF/WAVEを生成する。名前付き通常ファイル、または `-` で標準入力を読む。整数PCMの8・16・24・32ビット、モノラル・ステレオを扱う。

```sh
record-pcm | wav-wrap-stream - recorded.wav 2 48000 16
```

同じ非公開ファイルにヘッダーの予約領域とPCMを順に書く。EOFとフレーム境界を確認してから、RIFFとデータの長さを書き直す。PCMが奇数バイトならゼロを一つ追記する。ホストのメモリに入力全体を置かない。最大入力は1 GiBから44バイトを引いた長さ。途中のエラーやフレームの不足では宛先を維持する。 [保存条件](wave-stream.component.json)・[回帰試験](../../benchmarks/files/test_wav_wrap_stream.py)

## 試作した操作

コピーするブロックの前後に置く固定領域を `output.prefix_patch` と `output.suffix_patch` で確定し、必要な終端バイトを `output.on_end` で追加できる。各パッチは対象のバッファの実長で範囲を検査し、同じ領域で重なるフィールドを拒否する。受理後の各式には畳み込みの最終状態だけを渡し、ファイル操作、非全域な処理、外部呼び出しを許可しない。EOFまでの入力、固定領域と終端バイトを同じ出力予算で管理する。後置領域、終端バイトの順に出力してから先頭を更新する。いずれかの検査・書き込み・シークが失敗すれば発行しない。

固定の `copy_suffix` も指定する場合、出力の順序は前置バッファ、入力、固定の後置バッファ、`on_end` のバイトとなる。ランタイムは必要部分だけを私有の作業領域に写し、前置バッファそのものを更新しない。終端を一時ファイルに書いた後、先頭へ戻って前置部を更新する。置換には終端の生成、書き込み、クローズの成功が必要。入口の成功時まで確定を保留できる。

## ビルド

この研究ブランチの処理系をビルドし、リポジトリのルートで実行する。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo"/stdlib/{io,numeric,pcm}.spg.json \
   "$repo/apps/wav-wrap-stream/wave-stream.component.json" "$work/"
(
  set -eu
  cd "$work"
  "$repo/target/release/mizume" call wave.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"wave-stream.component.json"}],"output":"wav-wrap-stream","receipt":"summary"}'
)
```
