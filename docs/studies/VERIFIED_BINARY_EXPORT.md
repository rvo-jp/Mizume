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
