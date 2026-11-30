# PNGのCRCを承認済みネイティブ実装へ変換する
<!-- authority: agent -->

PNGのチャンク検査を、同じSPGから既定の純粋な実装とホストが承認した高速実装の両方へ変換した。チャンクの長さに応じた借用と検査の契約を保ったまま、既存の高速計算を再利用できるかを調べた。 [チャンク検査](../../apps/png-chunks/README.md)・[先行試作](https://github.com/rvo-jp/Mizume/blob/b4da0e363c34033058953b12e885ecb8a8462a97/docs/studies/PURE_CHECKSUM_PROVIDER.md)

## 変換と検証の境界

コンパイラは、バイト列の純粋な畳み込みのうち、状態とバイトを引数にするIEEE CRC-32の遷移と表が一致する箇所だけを変換する。正確に一致することを全256項目で調べ、前後のビット補数と空入力での状態を保つ。型と作用の検査は元のSPGに適用する。ホストの承認がある場合は、版固定済みのアーカイブから `crc32_z` をリンクする。アーカイブの実装が宣言どおりに振る舞うことはホストが信頼する前提であり、発行では実際にリンクした候補で保存条件を検証する。 [承認、作用、再検証の仕様](../PROTOCOL.md#承認した静的アーカイブで-crc-32-を高速化する)

既存のアーカイブ照合を再利用した。登録したハッシュとの不一致やシンボルの重複はリンク前に拒否する。静的実装を選んだ候補について、ネイティブの比較結果は再利用しない。誤った計算を返すアーカイブ、過去との比較、共有ライブラリの発行に付随する実行ファイルでも、以前の出力を置換しないことを確認した。CRCのために新しいSPG命令や一般化した差し替えAPIを追加する必要はなかった。

## 観測

処理系は `3853d83af69932fac8be18708073d8ef8dbaf4e3` を使用した。独立したPNG検査器と、同じzlibまたは `crc32fast 1.5.0` を使用できるRust実装を対照にした。23条件を名前付き入力と標準入力で照合し、二つの実画像の報告も一致した。3環境で開発版アプリ27件の保存条件387件を検証した。高速版とzlib版Rustはそれぞれ対象環境用の同じアーカイブを使い、動的ライブラリ一覧にlibzが無いことを確認した。 [実画像の出所と版](https://github.com/rvo-jp/Mizume/blob/b4da0e363c34033058953b12e885ecb8a8462a97/docs/studies/PNG_CHUNK_AUDIT.md)・[ハッシュと各試行](../measurements/png-chunks/compiler-crc/results.json)

| CPU時間中央値（ms） | 入力 | 純SPG | Mizume + zlib | Rust + zlib | Rust + crc32fast |
| --- | --- | ---: | ---: | ---: | ---: |
| macOS Arm | Webb 29.2 MB | 98.953 | 5.862 | 5.545 | 7.636 |
| macOS Arm | Exoplanet 18.3 MB | 63.062 | 5.609 | 5.779 | 5.801 |
| Debian Arm | Webb 29.2 MB | 99.314 | 11.626 | 10.317 | 9.494 |
| Debian Arm | Exoplanet 18.3 MB | 62.285 | 8.028 | 8.190 | 7.123 |

macOS Armでは純SPGから約11〜17倍になり、同じzlibを使うRustとのCPU時間差は約−3%〜+6%だった。Debian Armでは同じzlibを使うRustとの差は約−2%〜+13%で、`crc32fast` のRustには両入力で劣った。CRCの論理断片を8 KiBから既存読み取り窓と同じ32 KiBにしたところ、macOSのWebb画像で高速版の予行中央値は7.692 msから5.888 msになった。Rosettaではx86_64向け生成物を実行して出力を確認した。x86_64実機の性能は未計測。 macOS ArmではRustの99件と独立Pythonの544件を通し、Debian Armではアーカイブの照合と各バイナリの適用に関する30件を通した。

## 再現

対象環境ごとに [zlib v1.3.1 の固定ソース](https://github.com/madler/zlib/tree/51b7f2abdade71cd9bb0e7a373ef2610ec6f9daf) を展開する。比較では、同じ `crc32.o` をMizumeとRustへ静的にリンクした。zlibのソースルートで以下を実行する。環境ごとのアーカイブSHA-256は測定データにある。

```sh
CC=clang CFLAGS="-O3 -fPIC" ./configure --static
make crc32.o
ZERO_AR_DATE=1 ar rcs libz.a crc32.o
mkdir -p "$archives"
pin="$(shasum -a 256 libz.a | cut -d ' ' -f 1)"
cp libz.a "$archives/libz.a"
cp libz.a "$archives/$pin.a"
```

[Rust対照の固定版](https://github.com/rvo-jp/Mizume/tree/b4da0e363c34033058953b12e885ecb8a8462a97/benchmarks/files/projection_rust) は、作業用コピーの `src/bin/png-chunks-rust.rs` にあるzlib宣言を `#[link(name = "z", kind = "static")]` に変更してビルドする。画像を取得して [SHA-256](../measurements/png-chunks/compiler-crc/results.json) と照合し、処理系のワークツリーから比較を実行する。

```sh
RUSTFLAGS="-L native=$archives" cargo build --manifest-path "$control/Cargo.toml" \
  --release --locked --bin png-chunks-rust
python3 -m benchmarks.files.png_native_crc \
  --binary "$compiler" --rust "$control/target/release/png-chunks-rust" \
  --archives "$archives" --pin "$pin" \
  --input "$webb" "$webb_sha256" --input "$exoplanet" "$exoplanet_sha256"
```
