# png-export
<!-- authority: agent -->

PNGの署名・チャンク境界・順序・CRCを検査し、その走査で読んだバイトを名前付きファイルに保存します。入力と出力は各1 GiBまでです。通常のEOFと成功時の報告を確認した後に出力を置換します。形式違反、容量や読み書きの失敗、報告の失敗では以前の出力を保持します。

```sh
png-export image.png verified.png
png-export - verified.png < image.png
```

同じファイルを入出力に指定でき、正常な入力は同じバイト列に置換します。検査対象とJSONの報告は [png-chunks](../png-chunks/README.md) と同じです。パイプから取り込む場合の確定は、パイプが閉じて正常なEOFを得たときです。 JSONは入力の検査結果です。その後の置換が失敗する場合があるため、保存の成否は終了値で確認します。

## ビルド

開発版の処理系をビルドし、リポジトリのルートで実行します。

```sh
work="$(mktemp -d)"
cargo xtask app build png-export "$work/bin"
```

CRCを高速化するときは、[ホストが承認したアーカイブ](../png-chunks/README.md#ビルド) を同じ発行コマンドの環境に設定します。
