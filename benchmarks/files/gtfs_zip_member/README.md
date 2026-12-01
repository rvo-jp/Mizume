# 展開用ファイルを作らずにGTFS二版を比較する
<!-- authority: agent -->

`gtfs-stop-times` の構造を保ち、整列済みの二つの `stop_times.txt` を配布ZIPから読む試作。比較の関数と既存の発行入口を再利用し、比較用の6例のファイル表現をZIPへ変換する。両側の入力はそれぞれ一度だけ開き、通常の `deliver` でリンクしたホスト承認済みデコーダーが範囲読取りと展開を行う。

圧縮ファイル長、実際に読んだ圧縮バイト数、展開バイト数を独立に制限する。圧縮側には入口ごとと実行全体の既存パス予算も適用する。CRC、展開長、DEFLATEの正常な終端、圧縮範囲の消費を確認してから結果を出す。両入力を開く比較の早期停止は、ZIP側の行解析を止めた後も必要なバイトを終端まで検証する。名前付き出力では、どちらかが失敗した場合に旧ファイルを保つ。

デコーダーの名前とバイナリはホストが検査し、`MIZUME_APPROVED_ZIP_LINE_ARCHIVE` と `MIZUME_NATIVE_ARCHIVES` でアーカイブを固定する。対応できるABIと、提供コードがホストの読み取り範囲を守ることを承認する。この固定は受領したGTFSの発行元や版の証拠を兼ねない。再生では別に公開ZIP全体のSHA-256を照合する。承認した入力を運用で使う場合は、元ファイルを変更できない私有スナップショットで供給する。

この試作の入力は通常ファイルで、名前を指定した単一の非暗号化メンバーを各ZIPから取得する。Storedと、展開結果が空でないDeflateを検証した。固定したlibzipの圧縮データ取得APIでは展開長0のDeflateメンバーを空データとして扱うため、この試作では対応範囲に含めていない。索引のメモリ上限を独立に指定する機構はない。保持済みの事前検証からの発行は無効にしている。 [対象資料と既存の部分接続](../../../docs/studies/INTERACTIVE_LINE_OUTPUT.md#承認済みzipから表を一件だけ確定する)

## 再生

[libzip v1.12.1](https://github.com/nih-at/libzip/tree/8e037534ccd62f444abbe4ce265443ee74bbfeb3) と [zlib v1.3.1](https://github.com/madler/zlib/tree/51b7f2abdade71cd9bb0e7a373ef2610ec6f9daf) の固定版を取得する。次はmacOSで実行する。 `$libzip` と `$zlib` は各ソースの展開先、`$work` は試験専用のディレクトリ。

```sh
repo="$PWD"
cargo build --release --locked
cmake -S "$libzip" -B "$work/libzip" -DCMAKE_BUILD_TYPE=Release \
  -DBUILD_SHARED_LIBS=OFF -DBUILD_DOC=OFF -DBUILD_REGRESS=OFF -DBUILD_TOOLS=OFF \
  -DENABLE_COMMONCRYPTO=OFF -DENABLE_OPENSSL=OFF -DENABLE_GNUTLS=OFF \
  -DENABLE_MBEDTLS=OFF -DENABLE_BZIP2=OFF -DENABLE_LZMA=OFF -DENABLE_ZSTD=OFF
cmake --build "$work/libzip" --target zip
(cd "$zlib" && CC=clang CFLAGS="-O3 -fPIC" ./configure --static && make libz.a)
clang -O2 -fPIC -I"$libzip/lib" -I"$work/libzip" -I"$zlib" \
  -c "$repo/benchmarks/files/gtfs_zip_member/libzip_adapter.c" -o "$work/adapter.o"
libtool -static -D -o "$work/adapter.a" "$work/adapter.o" \
  "$work/libzip/lib/libzip.a" "$zlib/libz.a"
pin="$(shasum -a 256 "$work/adapter.a" | cut -d ' ' -f 1)"
mkdir -p "$work/archives"
cp "$work/adapter.a" "$work/archives/$pin.a"
```

MBTAの[2025年5月21日版](https://cdn.mbtace.com/archive/20250521.zip) と[5月22日版](https://cdn.mbtace.com/archive/20250522.zip) を取得する。再生コードでSHA-256を照合する。対照のRustは[先行研究の手順](https://github.com/rvo-jp/Mizume/blob/0512d2337a2a53fa8a9a1590c492655a9b6ac90f/docs/studies/GTFS_ARCHIVE_INPUTS.md#再現) の `projection_rust` へ固定パッチを適用した版。

```sh
python3 -m benchmarks.files.gtfs_zip_member.replay \
  target/release/mizume "$work/archives" "$pin" "$before" "$after"
python3 -m benchmarks.files.gtfs_zip_member.controls \
  target/release/mizume "$work/archives" "$pin"
python3 -m benchmarks.files.gtfs_zip_member.measure \
  target/release/mizume "$work/archives" "$pin" "$rust_control" "$before" "$after"
```
