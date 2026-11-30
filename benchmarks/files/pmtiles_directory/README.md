# PMTilesのディレクトリを上限付きで展開する試作
<!-- authority: agent -->

通常ファイルを一度開き、指定範囲を既存の読み取り予算のもとで読む。そのバイト列をzlibのgzip展開に借し、一つのメンバーを最後まで読んだときだけ出力を使う。CRC、展開サイズ、容量、切り詰め、余分な末尾と二番目のメンバーを保存例で確認する。座標から範囲を選ぶ処理には [先行する部分再現](https://github.com/rvo-jp/Mizume/tree/d3e124cca6ba9c01966280cc4ad6335edb305bd9/benchmarks/files/positioned#pmtiles) を使う。

macOSで [zlib v1.3.2](https://github.com/madler/zlib/tree/51b7f2abdade71cd9bb0e7a373ef2610ec6f9daf) を `./configure --static` と `make libz.a` でビルドし、この枝の処理系を `cargo build --release --locked` で用意する。

```sh
sh benchmarks/files/pmtiles_directory/build.sh "$PWD/target/release/mizume" "$zlib_source" "$work"
python3 benchmarks/files/pmtiles_directory/check_directories.py \
  "$PWD/target/release/mizume" "$work" "$sparse_pmtiles" "$range_manifest"
```

比較器は実アーカイブのルートとリーフの元バイトをPythonのgzipで展開し、各範囲の出力と照合する。外部呼び出しのある同じプログラムに成功時のみの置換条件を追加すると、Kernelはファイル効果を確定できず発行を拒否する。試作は結果の比較に私有の出力先を使う。

## 一度開いたアーカイブからPNGを選ぶ

`select-pmtiles` は、gzipのディレクトリと非圧縮のPNGを持つPMTiles v3のタイルをHilbert IDで選ぶ。処理系の範囲操作でヘッダー、圧縮ディレクトリ、PNG本体を同じ開いたファイルから読む。Cアダプターは渡されたヘッダーやディレクトリだけから次の範囲を求める。試作で許すのは最大四つのディレクトリと、圧縮・展開それぞれ128 KiB、PNG 2 MiBまで。全アーカイブの検証や、PNGのCRC検査は行う工程を分ける。

対照には先行する30.5 GBの部分再現と、公式ツールで同じ地形資料から取り出したボストンの小片を使う。公式CLIは [v1.31.2](https://github.com/protomaps/go-pmtiles/releases/tag/v1.31.2)。比較器はボストンの入力ハッシュを照合する。出力を別のファイルに保持し、抽出と `png-export` の両方が成功した後に宛先を置き換える。二つの出力を公式ツールとバイト単位で照合し、欠落、ディレクトリのCRC違反、切り詰め、PNGのCRC違反で以前の出力を維持する。運用では開いたファイル自体を上書きせず、別ファイルを作ってからパスを置き換える。

```sh
"$pmtiles" extract \
  https://r2-public.protomaps.com/protomaps-sample-datasets/terrarium_z9.pmtiles \
  "$work/boston-z9.pmtiles" --minzoom=9 --maxzoom=9 \
  --bbox=-71.12,42.31,-71.03,42.39 --download-threads=1 --overfetch=0
python3 benchmarks/files/pmtiles_directory/check_tiles.py \
  "$work/select-pmtiles" "$png_export" "$pmtiles" "$sparse_pmtiles" "$work/boston-z9.pmtiles"
```
