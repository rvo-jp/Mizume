# ffprobe の公開出力を改訂しながら、時間長を検証する

FFmpeg はフレームの長さを表す `AVFrame.pkt_duration` を非推奨にし、`AVFrame.duration` を追加した。公開 CLI の `ffprobe` では移行期間に両方を出力し、旧フィールドの廃止時に実装、XML スキーマ、FATE の期待出力を変更した。廃止コミットの差分は38ファイルに及ぶ。上流の出力処理は各形式で共通の宣言を使う。FATE には一致しない期待出力を一括生成する `GEN=1` があり、ファイル数は手作業の回数を表さない。 [併存の提案](https://ffmpeg.org/pipermail/ffmpeg-devel/2022-July/298988.html)・[廃止コミット](https://ffmpeg.org/pipermail/ffmpeg-cvslog/2024-March/141209.html)・[FATE の設定](https://www.ffmpeg.org/fate.html#Makefile-variables)

## 三つの配布版の確認

FFmpeg 5.1.6、6.1.2、7.0.2 を公式アーカイブからビルドした。各版で FATE の `ffprobe` 用8件を実行し、5.1.6 が生成した同じ NUT 入力に対して JSON と XML スキーマを調べた。スキーマと JSON のフレームでは、旧名のみ、併存、新名のみの順に移行した。パケットのフィールド名は変わらない。併存版では両名の値を照合し、ストリーム番号、時刻、時間長で照合した同じ NUT の14フレーム・14パケットは三版で一致した。 [計測記録](../measurements/ffprobe-duration.json)

一方、別途作った48 kHz・5,001サンプルの WAV では、7.0.2 でパケットとフレームの分割が `[2048, 2048, 905]` から `[4096, 905]` に変わった。WAV の既定サイズを入力に応じて決める上流の変更と一致し、7.0.2 に `-max_size 4096` を渡すと旧版の分割に戻った。既存の結果列をそのまま比較すれば正常な変更を拒否する。各パケットとフレームを時刻順に読み、全サンプルに重複や欠落がなく、出力秒数がサンプル数と一致することを調べると、三版とも合格した。 [既定サイズの変更](https://ffmpeg.org/pipermail/ffmpeg-cvslog/2024-March/141109.html)・[共通のサイズ計算への切り替え](https://ffmpeg.org/pipermail/ffmpeg-cvslog/2024-March/141410.html)

## 候補で期待出力を再生成した場合

7.0.2 のパケット出力で秒数だけを2倍にした、意図的な異常候補を用意した。既存の FATE は拒否した。`make fate-ffprobe GEN=1` で8件の期待出力を上書きすると、同じ候補で FATE は全件合格し、XML スキーマにも適合した。別に保持した NUT 観測と、WAV のサンプル数から導く秒数の条件は、どちらもパケット出力の異常を検出した。フレーム側の照合結果は一致した。 [故障の観測値](../measurements/ffprobe-duration.json)

保護する条件には少なくとも二種類あった。公開名の追加や廃止は対象の出力と版を指定して承認できる。分割を変えても保つべき条件は、同じファイルの範囲を覆い、時間の単位が一致することとして表現できる。現行 Mizume の発行条件では結果列の保持とビューの改訂を扱う。今回は独立スクリプトで照合できたため、次の設計候補は、承認済みの時間長の条件を出力名や分割の変更後にも引き継ぎ、既存の発行手順と重複する定義を減らせるかどうか。評価対象は上流の FFmpeg と独立した検査。Mizume と対照での保守費用、欠陥流出率の比較は残る。 [現行の発行条件](../PROTOCOL.md#発行時に既存の結果列とビューを維持する)

## 再現

macOS arm64 で Python 3.11 以降、Clang、Make、tar、xmllint を使用した。[FFmpeg の公式アーカイブ](https://ffmpeg.org/releases/)から取得した三つの `ffmpeg-<version>.tar.xz` を同じディレクトリに置く。スクリプトは SHA-256 を照合し、一時領域に三版と異常候補をビルドする。FATE の対象サンプルはその場で生成する。

```sh
python3 -m benchmarks.compatibility.ffprobe_duration /path/to/archives
```
