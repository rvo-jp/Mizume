# wav-source-audit
<!-- authority: agent -->

PCM WAVE の `data` チャンクと、独立に指定した生の PCM ファイルの内容を照合します。WAVE の検査、PCM の完全一致、指定したピーク上限のすべてを満たしたとき、チャンネル数、サンプルレート、ビット数、ブロック幅、フレーム数、チャンク数、ピーク、スピーカー配置を JSON 一行で出力します。項目は `wav-layout --mode combined` と同じです。

```sh
work="$(mktemp -d)"
cargo xtask app build wav-source-audit "$work/audit"
"$work/audit/wav-source-audit" recording.wav approved.pcm 32768
```

二つの入力は通常ファイルで、各1 GiBまでです。入力は読み取り専用で一度ずつ開き、最大65,532バイトの範囲ごとに照合します。ヘッダーやパディングを生 PCM の一部として扱いません。結果は両方の入力を閉じた後に出します。入力は検査中に変更されない版を指定します。 [対応する形式](../wav-layout/README.md)・[生成元のPCMとの照合](../wav-wrap/README.md)

不正な形式には `wav-layout` と同じ診断を返します。内容や長さが違えば `source_mismatch`、ピークが上限を超えれば `peak_exceeded` を標準エラーに返し、終了値を65にします。入出力の失敗は74、引数の誤りは64です。 [保存条件](audit.component.json)
