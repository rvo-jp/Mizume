# 検査したバイナリと公開したバイナリの対応
<!-- authority: agent -->

## 仮説と採用条件

バイナリSTLを検査してから別の工程へ渡す場合、同じ名前を再度開いてコピーすると、検査したファイルと渡すファイルの内容が一致しない場合がある。宛先と同じファイルシステムに非公開の候補を作り、その候補を検査すれば、原本を再度開かずに検査したバイトを渡せる。ファイル名の置換は検査・書き込みの成功後に限る。通常ファイルと標準入力を対象にし、出力は名前付きファイルとする。電源断後の永続性や同じ宛先への並行書き込みの調停は別の性質として扱う。

まず現在のツールで、原本を読みながら検査と候補の書き込みを兼ねる方式と、候補を先に作り一度読み直して検査する方式を対照にする。両方式で宣言件数、非有限値、切断、余分なバイト、旧宛先の保持、通常ファイル・パイプからの入力を確かめる。成果物を独立してハッシュ照合し、実データと拡大データで比較する。

単一走査が既存方式の二工程に対して少なくとも約25%のCPUまたは経過時間を削減できるか、同じ保証で複数の利用側の手続きを大幅に減らせる根拠がある場合に、固定幅の畳み込みと既存の一時出力を結ぶ変更を試作する。両方の方式とも書き込む上限を同じにする。古い宛先を維持すること、検査とコピーの対象を一致させること、問題の診断を区別することは採用前に確認する。

## 実装と結果

Rustで同じ検査を行う二つの対照を組み、入力を読みながら一時ファイルにも渡す方式と、候補を作ってから候補を読み直す方式を比較した。初回の測定では一走査でCPU時間が約38〜45%減り、試作の基準を満たした。既存のMizumeバイト畳み込みでも、入口が成功したときだけ候補を確定する保存条件を使って、同じファイル結果と診断を得た。 [バイト版とRust対照のコミット](https://github.com/rvo-jp/Mizume/tree/dbd7d032)

固定幅の候補は、同じ読取り窓を検査と一時ファイルへの書き込みに使う。汎用の変換器の追加は避け、前回の固定幅畳み込みに同じバイト列のコピーだけを加えた。診断状態、読取上限、出力容量、入口の成功を既存の処理系で検証する。STLの規則は不透明な状態を返す標準モジュールにまとめ、読取り専用の `stl-check` と保存用の `stl-export` の両方が参照する。読み取りと書き込みの失敗は処理系が同じ一時出力を破棄する。 [仕様](../PROTOCOL.md#検査したバイトをそのまま保存する)・[標準モジュール](../../stdlib/README.md#binary_stl)

| macOS arm64、CPU中央値 | Mizume固定幅 | Mizumeバイト | Rust一走査 | Rust候補を再読 |
| --- | ---: | ---: | ---: | ---: |
| 3DBenchy、11,285,384 B、15回 | 11.20 ms | 60.41 ms | 12.67 ms | 19.94 ms |
| 三角形8倍、90,282,484 B、9回 | 66.15 ms | 473.17 ms | 72.51 ms | 132.57 ms |

同じ入力、検査範囲、出力ハッシュ、旧宛先の維持条件で、実行順を交替して測定した。固定幅のMizumeとRust一走査の経過時間中央値は、順に16.71/16.81 ms、82.16/87.32 msだった。Mizume固定幅のCPU時間は従来のバイト版の約1/5.4と1/7.2。Rustの成熟した一走査方式でも同等の性能で実現できる。 [測定値](../measurements/binary-stl/verified-export/results.json)・[試行](../measurements/binary-stl/verified-export/trials.jsonl)

有限値でないレコード、途中のEOF、末尾の余りがある場合はファイルを確定しなかった。実際の書き込み失敗は子プロセスのファイルサイズ上限を100バイトにして検査した。旧宛先の内容を維持し、一時ファイルが残らないことを確認した。入力と出力が同一の名前の場合、合格した内容を保持し、失敗でも入力を維持した。処理系が取得したバイト列を検査・保存するため、通常ファイルの名前を後から開き直す必要がない。競合する書込みの調停や電源断後の永続性は測定の対象外。 macOS arm64とDebian arm64で25アプリの保存済み354条件を発行し、Debianでは最低Rust版1.89でビルドして関連29件も通した。 macOSのRust試験99件は通過した。Pythonの全539件では既存の発行試験一件が最初の実行で失敗し、同じ処理系を使った単独再実行で通過した。初回は以前の契約の照合を終えられず、発行用プローブを実行する前に停止していた。

## 再現

[STL検査で固定した実入力と拡大方法](BINARY_STL_VALIDATION.md#再現)を使う。リポジトリのルートで、開発版とRust対照をそれぞれ `--release --locked` でビルドする。Rust対照は `benchmarks/files/projection_rust/Cargo.toml` の `stl-export-rust`。

```sh
python3 -m benchmarks.files.stl_export \
  --binary "$mizume" --rust "$rust_export" --byte-revision dbd7d032 \
  --input "$stl" --sha256 6ab57f1c3f8e86bc3cbd302c6fa6270acf06277c6335454e922419c25d42e97e \
  --rounds 15
```

## 可変長のPNGを検査して保存する

チャンクごとに幅が変わるPNGにも、同じ出力規則を適用した。既存のブロック出力に、状態が次の幅を指定する読み取りを接続した。PNGの読取り専用検査と保存には、不透明な状態を持つ一つの標準モジュールを使う。CLIは要求する効果と入口の結果をそれぞれ定める。署名、チャンク境界、順序、CRCを走査し、実際に走査したバイトを一時出力に書く。EOFと報告の書き込みを確認してから、以前のファイルを置換する。 [標準モジュール](../../stdlib/README.md#png)・[検査](../../apps/png-chunks/README.md)・[保存](../../apps/png-export/README.md)

比較した四つのストリーム対応方式は、23の形式条件を名前付き入力とEOFまで送った標準入力で照合した。正常時は出力のバイト一致、不正時とファイルサイズ上限による書込み失敗では旧出力の保持を確認した。7バイトの入力窓では、論理断片が複数の読み取り窓をまたぐ。IENDの後で標準入力が開いたままなら確定を待ち、余分な1バイトが届いたときはすぐ拒否した。出口の報告先を閉じたパイプに変えると、書き込み失敗への対応前はSIGPIPEで終了し、一時出力が残った。修正後は終了値74で一時出力を破棄し、以前のファイルを保持した。macOS Arm、Debian Arm、Rosettaで28アプリ・394件の発行条件と、関連する13件の回帰試験を通した。macOS ArmではRust 99件と、作用・出力・アーカイブに関する67件も通した。 [独立試験](../../benchmarks/files/test_png_export.py)・[環境とハッシュ](../measurements/png-chunks/verified-publication/results.json)

比較では二つの実画像から保存したバイトのSHA-256も各試行で照合した。Rustの二段階方式は私有の候補へ先にコピーし、その候補を検査して同じ候補を確定する。入力が安定した通常ファイルの場合は `std::fs::copy` を使う対照も加えた。macOSではコピーオンライトを選択できる。これは標準入力や書き込み中の入力の上限制御を含む比較から外した。 [Rustのファイルコピー](https://doc.rust-lang.org/stable/std/fs/fn.copy.html)・[macOSのクローン操作](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/man/man2/clonefile.2)

| CPU時間中央値（ms） | 入力 | Mizume 一走査 | Rust 一走査・同じzlib | Rust 一走査・crc32fast | Rust 一時コピー後に検査 | Rust `fs::copy` 後に検査 |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| macOS Arm | Webb 29.2 MB | 13.96 | 13.48 | 15.44 | 26.64 | 6.99 |
| macOS Arm | Exoplanet 18.3 MB | 10.73 | 10.94 | 10.89 | 18.90 | 6.93 |
| Debian Arm・出力tmpfs | Webb 29.2 MB | 15.49 | 14.37 | 13.21 | 16.88 | 15.94 |
| Debian Arm・出力tmpfs | Exoplanet 18.3 MB | 10.05 | 9.71 | 9.05 | 11.33 | 11.44 |
| Debian Arm・同じext4 | Webb 29.2 MB | 16.11 | 15.28 | 14.08 | 16.09 | 16.47 |
| Debian Arm・同じext4 | Exoplanet 18.3 MB | 10.54 | 10.37 | 9.60 | 11.00 | 11.35 |

macOSの一走査は同じzlibを使うRustとCPU時間で約−2%〜+4%だった。同じAPFSボリュームでは、ファイルシステムを使ったRust対照が安定した名前付き入力で最速だった。Debianでは両方をext4に置いても、この対照は一走査のRustを上回らなかった。可変長の検査付き出力を採用する根拠は、同じ構造でファイルとパイプを扱い、検査対象と保存対象を一致させられることにある。名前付き通常ファイルでは、ファイルシステムが提供するコピーも性能の判定に含める。値は予熱後15回の中央値で、経過時間と全試行も記録した。Debianの子の最大RSSは計測器の起動時から同じ値で、プログラムごとの比較から外した。 [各試行](../measurements/png-chunks/verified-publication/results.json)

[CRC比較](PNG_CRC_LOWERING.md#再現) の版固定済みアーカイブ、二つの実画像、SHA-256を使う。比較スクリプトはハッシュ付きのアーカイブと `libz.a` の一致を確認する。Rustバイナリもこの `libz.a` を参照するよう、次のコマンドでビルドする。一時出力の置き場所は `TMPDIR` で選べる。

```sh
RUSTFLAGS="-L native=$archives" cargo build \
  --manifest-path benchmarks/files/projection_rust/Cargo.toml --release --locked \
  --features png-bench --bin png-pipeline-rust
python3 -m benchmarks.files.png_publication \
  --binary "$compiler" \
  --rust benchmarks/files/projection_rust/target/release/png-pipeline-rust \
  --archives "$archives" --pin "$pin" \
  --input "$webb" "$webb_sha256" --input "$exoplanet" "$exoplanet_sha256"
```

## PCMの一走査でRIFF/WAVEを生成する

`wav-wrap` は形式と申告長から44バイトのヘッダーを組み立て、名前付きファイルまたはパイプのPCMを順次コピーする。初期の実装は入力全体と完成品を所有バッファに置き、8 MiBまでだった。ストリーム版はヘッダーと必要なパディングだけをメモリに用意し、入力と同じ一時ファイルへ書ける前置・後置バッファを既存のブロックコピーに加えた。パイプが申告長に達しても、EOFまでは宛先を維持する。余分な1バイト、早いEOF、ヘッダーやパディングの書込み失敗でも以前の出力を保持した。 [アプリの仕様](../../apps/wav-wrap/README.md)・[検査と確定](../../benchmarks/files/test_wav_wrap.py)

NASAの二音源から全PCMを取り出し、通常ファイルとパイプで処理した。走行音は出力全体が元のWAVEと同一だった。飛行音は元ファイルに付随チャンクがあるためヘッダーの配置が異なり、独立したデコーダーが返した全サンプルとメタデータは一致した。走行音を10回連結した約150 MBでも同じ手順で確認し、MizumeのピークRSSの中央値は約1.44〜1.46 MBだった。

| Apple M1、CPU時間中央値 | PCM長 | Mizume、32 KiB | Rust標準コピー | Rust、32 KiB |
| --- | ---: | ---: | ---: | ---: |
| 走行音、通常ファイル | 14,994,000 B | 10.59 ms | 20.72 ms | 11.67 ms |
| 走行音、パイプ | 14,994,000 B | 12.38 ms | 24.20 ms | 12.46 ms |
| 飛行音、通常ファイル | 11,520,000 B | 8.81 ms | 16.38 ms | 9.23 ms |
| 飛行音、パイプ | 11,520,000 B | 8.62 ms | 16.60 ms | 8.87 ms |
| 走行音10回、通常ファイル | 149,940,000 B | 160.59 ms | 411.86 ms | 182.01 ms |
| 走行音10回、パイプ | 149,940,000 B | 192.04 ms | 412.42 ms | 198.28 ms |

実行順を交替して9回ずつ測り、パイプの測定には受け取り側のCPUだけを含めた。Rustも申告長とEOFを照合し、同じディレクトリに候補を書いて成功時に置き換える。Rustに32 KiBのバッファを指定するとCPU時間の差の大半が消えた。この結果から言えるのは、バッファ容量を制限したまま同等に近い性能でWAVEを生成できたこと。上限を超える標準入力の診断と、出力を閉じる失敗の扱いには差がある。 [ハッシュと実行記録](../measurements/wav-wrap/results.json)

再現は[比較を固定した研究ブランチ](https://github.com/rvo-jp/Mizume/tree/16a5eef7)を使う。[WAVE走査の記録](../measurements/wave-peaks/results.json)にある取得先とSHA-256で音源を照合し、同ブランチから実行する。

```sh
cargo build --locked --release
cargo build --locked --release --manifest-path benchmarks/files/projection_rust/Cargo.toml --bin wav-wrap-rust
python3 -m benchmarks.files.wav_wrap \
  --binary target/release/mizume \
  --rust benchmarks/files/projection_rust/target/release/wav-wrap-rust \
  --input "$rover" 7a6642b722a031dbf5e273740dca081dea0ff2727d911c291472f28bb522400c 1 \
  --input "$flight" 30a067599bbdb31ce689d884e1ca6980e151780583d2ec323723473ee38ae31b 1 \
  --input "$rover" 7a6642b722a031dbf5e273740dca081dea0ff2727d911c291472f28bb522400c 10 \
  --rounds 9
```

## 借りた範囲をまとめて出力に追加する

駅構内のTSVと配布物の差分報告では、入力から借りたIDや名前を出力へ追加するたびに、長さの取得、領域の拡張、位置を指定したコピーが必要だった。`append_view` に置き換えると、駅の単独・一括点検で169ノード、配布物差分で135ノードを削減できた。コピー元のビューを一度評価し、容量を確保してから連結する。自身から借りた範囲は、領域が移動した場合も移動後の初期化済みバイトを使う。 [操作の意味](../DESIGN.md#バイトバッファとファイル)

macOSとDebianのarm64で、強制的に領域を移すC検査をASanとUBSanで実行した。容量と確保失敗、保存候補を作った後のバッファ変更も照合した。両環境で駅の単独・一括点検の報告と、公開v0.12.0からv0.13.0のソース添付差分1,407バイトは従来の結果と一致した。 [保存の回帰試験](../../benchmarks/files/test_output_writes.py)・[配布差分の照合値](../measurements/native-portability/release-build/v0.13.0.json)

## 実際に使うバイト範囲を同じSHA処理に渡す

駅構内グラフ、ZIPの展開済みメンバー、PMTilesの圧縮タイル、配布添付のマニフェストを、標準モジュールの `sha256_hash_view` で照合する。各アプリが選ぶ承認の対象は従来どおり。同じ完全範囲の走査、末尾の処理とサイズ上限を共通化し、既存のストリーム処理とC公開の契約を引き継いだ。依存を保存するノードを含めると計10ノード減った。 [標準モジュール](../../stdlib/README.md#sha256_view)・[独立SHAとの照合](../../benchmarks/native/test_sha256_view.py)

両arm64で42アプリの発行条件606件、部分ビューの正誤18件、MBTA二版・DINOv2・ZCTA・公開ソース二版での同一出力を確認した。v0.13.0と比較して、この四アプリ以外のSPGは同一。実行ファイルはいずれも共通ランタイムの更新を含む。 [実データの再現手順](../../apps/zip-member/README.md)・[配布比較の照合値](../measurements/native-portability/release-build/v0.13.0.json)
