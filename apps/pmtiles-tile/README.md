# pmtiles-tile
<!-- authority: agent -->

ローカルのPMTiles v3から地図座標のタイルを選び、PNGの格納バイトを検査して一枚保存する。実行時は、発行したネイティブ実行ファイル、入力アーカイブ、出力先を使う。 macOSとGNU/Linuxのarm64実行ファイルはv0.9.0の添付から入手できる。 [配布物](https://github.com/rvo-jp/Mizume/releases/tag/v0.9.0)

```sh
pmtiles-tile terrarium_z9.pmtiles tile.png 9 511 0
```

座標はズーム0〜31と、そのズームで有効な0始まりの列・行。内部索引にgzip、タイルに追加圧縮なしのPNGを使うアーカイブに対応する。選択したタイルの上限は2 MiB。ヘッダー、訪れた四つまでの索引、選択したPNGだけを同じファイルから読み、上限は合計2,621,567バイト。訪れた索引では、選択されない項目の範囲も宣言された区画と照合する。アーカイブ全体の区画重複、親子のタイルID範囲、未訪問の索引は検査対象外。 [PMTiles v3仕様](https://github.com/protomaps/PMTiles/blob/main/spec/v3/spec.md)

入力を閉じ、PNGのシグネチャ、チャンクの構造・順序、CRCと終端を確認してから、出力先を一度だけ置き換える。IDATの復号や画素の検査は行わない。出力は既存の通常ファイルか未作成の名前にする。末端がシンボリックリンク、FIFO、ディレクトリなどの場合は65と `output_not_regular`、入力と同一実体の場合は65と `output_input_alias`。実行中は入力の名前と内容、宛先の名前を安定させる。 [PNGの検査範囲](../png-export/README.md)・[出力先の検査](../../docs/PROTOCOL.md#宛先を通常ファイルに限定する)

終了値は成功時0、座標が不正なら64、形式違反または上限超過は65、メモリ確保に失敗すると66、対象タイルがなければ67、入出力エラーは74。PNGの構造検査に失敗した場合は65と `{"error":"invalid_tile_png"}` を返す。これらの失敗時は、出力を置換しない。

## 発行

発行には現行の開発版と、アーカイブ承認値に一致する静的zlib依存を使う。macOS arm64・x86_64ではApple Clang 21とSDK 26.5、Debian arm64は12.15のClang 16とGNU ar 2.40、Debian x86_64は13.7のClang 19とGNU ar 2.44で承認値を作った。zlibが担当するのは索引gzipの展開。座標、索引範囲、PNGと保存の規則はSPGに記録する。 [zlib固定コミット](https://github.com/madler/zlib/tree/da607da739fa6047df13e66a2af6b8bec7c2a498)・[承認値と発行条件](tile.component.json)

```sh
work=$(mktemp -d)
sh tools/build_zlib_archive.sh apps/pmtiles-tile/native/archive.c "$zlib_git" "$work/archives"
MIZUME_NATIVE_ARCHIVES="$work/archives" \
  python3 tools/build_application.py pmtiles-tile --mizume ./target/release/mizume \
    --directory "$work/application"
python3 -m benchmarks.files.pmtiles_tile "$work/application/pmtiles-tile"
```

Rosetta上で発行する場合は、アーカイブ生成を `arch -x86_64 /bin/sh` で実行し、x86_64向け処理系を指定する。 [実データと拒否条件の照合](../../docs/studies/POSITIONED_FILE_INPUT.md#単一のネイティブcliでローカルのタイルを保存する)
