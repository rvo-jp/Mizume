# 一走査のZIPを比較する
<!-- authority: agent -->

同じコンポーネントを純粋なSPGのCRCと、ホストが承認したzlibのCRCで発行する。対照はRustの `zip` 9.0.0で `ZipWriter::new_stream` と非圧縮メンバーを使う。三方式とも32 KiBの読取り窓、出力1 GiBの上限、同じディレクトリの一時ファイルからの置換を用いる。各回でZIPの構造、独立した展開結果とSHA-256を照合する。

VBB Verkehrsverbund Berlin-Brandenburg GmbHの2025年5月21日運行日例外表を取得する。配布データにはCC BYが適用される。比較の大きい入力は同じ表を64回連結する。 [VBBの配布と表示条件](https://daten.berlin.de/datensaetze/vbb-fahrplandaten-via-gtfs)・[固定した入力](https://vbb-gtfs.jannisr.de/2025-05-21/calendar_dates.csv)

[既存の手順](../../../docs/studies/PNG_CRC_LOWERING.md#再現) でzlib v1.3.1の同じ `crc32.o` をアーカイブにする。処理系と対照をこの版からビルドし、リポジトリのルートで次を実行する。 `$archives/$pin.a` は実行するホスト向けの承認済みアーカイブ。

```sh
cargo build --locked --release
cargo build --locked --release --manifest-path benchmarks/files/zip_forward/rust/Cargo.toml
python3 -m benchmarks.files.zip_forward.compare \
  target/release/mizume benchmarks/files/zip_forward/rust/target/release/zip-store-rust \
  "$calendar_dates" 2dfc070e85c1ca4acc0200097f6a1ca6a34b42ba7d50e5b5e1006dd53afdad4f \
  "$archives" "$pin"
```

互換性の照合にはCPython、Info-ZIPの `unzip`、libarchiveの `bsdtar` を使う。macOSの入出力失敗の照合は一時ファイルを作るこのアプリだけを対象にする。

```sh
clang -dynamiclib benchmarks/files/zip_forward/output_faults.c -o "$work/output_faults.dylib"
python3 -m benchmarks.files.zip_forward.interoperability \
  target/release/mizume "$calendar_dates" --io-fault-library "$work/output_faults.dylib"
```

## 組み込みCRCの照合

同じコンポーネントを古い処理系で生成した比較も使う。古い処理系は `6fc3a78f`、この枝の処理系は対象のアーキテクチャでリリースビルドする。Rustの対照と承認したzlibも同じアーキテクチャ向けにビルドする。

```sh
python3 -m benchmarks.files.zip_forward.compare \
  "$candidate" "$rust" "$calendar_dates" \
  2dfc070e85c1ca4acc0200097f6a1ca6a34b42ba7d50e5b5e1006dd53afdad4f \
  "$archives" "$pin" --prior "$prior" --implementation aarch64_ieee
python3 -m benchmarks.files.zip_forward.probe_crc "$candidate" arm64
```

x86_64では `--implementation slicing_by_8` と `x86_64` を指定する。照合器は正常な発行で処理系がClangへ渡したIRから共通CRC関数を取り出し、初期値32ビットと入力64ビットの基底、0〜7バイトの非整列、窓の境界、分割した初期値、保護ページ直前の短い範囲を独立したzlibと照合する。
