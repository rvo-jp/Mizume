# ffprobe の公開出力を改訂しながら、時間長を検証する
<!-- authority: unknown -->

FFmpeg はフレームの長さを表す `AVFrame.pkt_duration` を非推奨にし、`AVFrame.duration` を追加した。公開 CLI の `ffprobe` では移行期間に両方を出力し、旧フィールドの廃止時に実装、XML スキーマ、FATE の期待出力を変更した。廃止コミットの差分は38ファイルに及ぶ。上流の出力処理は各形式で共通の宣言を使う。FATE には一致しない期待出力を一括生成する `GEN=1` があり、ファイル数は手作業の回数を表さない。 [併存の提案](https://ffmpeg.org/pipermail/ffmpeg-devel/2022-July/298988.html)・[廃止コミット](https://ffmpeg.org/pipermail/ffmpeg-cvslog/2024-March/141209.html)・[FATE の設定](https://www.ffmpeg.org/fate.html#Makefile-variables)

## 三つの配布版の確認

FFmpeg 5.1.6、6.1.2、7.0.2 を公式アーカイブからビルドした。各版で FATE の `ffprobe` 用8件を実行し、5.1.6 が生成した同じ NUT 入力に対して JSON と XML スキーマを調べた。スキーマと JSON のフレームでは、旧名のみ、併存、新名のみの順に移行した。パケットのフィールド名は変わらない。併存版では両名の値を照合し、ストリーム番号、時刻、時間長で照合した同じ NUT の14フレーム・14パケットは三版で一致した。 [計測記録](../measurements/ffprobe-duration.json)

一方、別途作った48 kHz・5,001サンプルの WAV では、7.0.2 でパケットとフレームの分割が `[2048, 2048, 905]` から `[4096, 905]` に変わった。WAV の既定サイズを入力に応じて決める上流の変更と一致し、7.0.2 に `-max_size 4096` を渡すと旧版の分割に戻った。既存の結果列をそのまま比較すれば正常な変更を拒否する。各パケットとフレームを時刻順に読み、全サンプルに重複や欠落がなく、出力秒数がサンプル数と一致することを調べると、三版とも合格した。 [既定サイズの変更](https://ffmpeg.org/pipermail/ffmpeg-cvslog/2024-March/141109.html)・[共通のサイズ計算への切り替え](https://ffmpeg.org/pipermail/ffmpeg-cvslog/2024-March/141410.html)

## 候補で期待出力を再生成した場合

7.0.2 のパケット出力で秒数だけを2倍にした、意図的な異常候補を用意した。既存の FATE は拒否した。`make fate-ffprobe GEN=1` で8件の期待出力を上書きすると、同じ候補で FATE は全件合格し、XML スキーマにも適合した。別に保持した NUT 観測と、WAV のサンプル数から導く秒数の条件は、どちらもパケット出力の異常を検出した。フレーム側の照合結果は一致した。 [故障の観測値](../measurements/ffprobe-duration.json)

## 一つの承認条件を後続の発行に適用する

FFmpeg の三版と同じ異常版を静的アーカイブにまとめ、Mizume・Rust・C++ の実行ファイルにそれぞれ同じアーカイブをリンクした。FFmpeg の公開 CLI の入口を呼び出し、初回試験では観測器で旧名と新名を解決し、各行の開始位置、ティック数、マイクロ秒を渡した。検査に必要な範囲と単位は Git の一つの承認ファイルに保存した。

Mizume の発行は、同じ条件で三配布版を受理した。公開名の移行や、WAV の分割数が3から2になる変更でも承認の更新は0件。異常版はパケットの最初の区間で発行を拒否した。観測値は4,096ティックに対して170,667マイクロ秒で、48 kHzなら85,333マイクロ秒と報告される。拒否時に確定済み SPG と発行先を保持し、合格時には発行した成果物と承認ファイルのハッシュを記録した。 [発行の実測](../measurements/ffprobe-partition-release.json)・[契約の形式](../PROTOCOL.md#分割を変更できる連続範囲を検査する)

Rust・C++ の対照は、同じ承認ファイルと観測器に共通の独立照合を接続して、同じ三配布版を受理し、同じ異常版を拒否した。Mizume では、この条件の照合と拒否時のロールバックを標準の発行操作に含めた。観測器には、公開名を解決して検査に必要なデータを取り出す作業が残る。独立した実プロジェクトで、その準備と承認条件の引き継ぎが総費用や欠陥の流出に与える効果を測る。

## 観測器から公開名への依存を取り除く

観測器に埋め込んでいたフィールドの対応付けを、Git の承認契約へ移した。観測器は実行結果の JSON をケース名に結び付けて渡す。Kernel はフレームとパケットを分け、各役割をそのビューに承認された名前から取得する。フレームでは旧名と新名の併存を認め、両方の値が一致することを検査する。三配布版とも、同じ契約と観測器で発行できた。

異常候補には、従来の秒数の故障に加え、パケットの数値を保ったまま公開名をフレームの旧名に置き換えた版を用意した。フレームの別名をパケットにも適用する対照はこの改名を受理した。ビューごとに名前を限定すると、Mizume と同じ設定を持つ Rust・C++ は両方の異常候補を拒否した。承認条件を持ち運べる範囲を確認できた。実際の調査時間と設定・検査の維持費用に生じる差は今後測る。 [三方式の同一契約による発行結果](../measurements/ffprobe-partition-release.json)

## 再現

macOS arm64 で Python 3.11 以降、Clang、Make、tar、xmllint を使用した。[FFmpeg の公式アーカイブ](https://ffmpeg.org/releases/)から取得した三つの `ffmpeg-<version>.tar.xz` を同じディレクトリに置く。スクリプトは SHA-256 を照合し、一時領域に三版と異常候補をビルドする。FATE の対象サンプルはその場で生成する。発行の再現には Rust、Git、Apple libtool も使用した。

```sh
python3 -m benchmarks.compatibility.ffprobe_duration /path/to/archives
cargo build --release --locked
MIZUME_NATIVE_TIMEOUT_MS=8000 python3 -m benchmarks.compatibility.ffprobe_partition_release /path/to/archives
```
