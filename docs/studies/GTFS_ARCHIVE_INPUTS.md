# GTFSのZIPから停車時刻を比較する
<!-- authority: agent -->

[停車時刻の比較](GTFS_STOP_TIME_DIFF.md) は二つの `stop_times.txt` を読む。MBTAの公開ZIP三版では、各アーカイブは約19〜22 MBで32メンバーを持ち、対象だけでも展開すると約109〜130 MBある。目的は、日常の比較で一時展開が必要か、読み取りと検査を既存の行処理へどう接続できるかを確かめること。ZIPの索引とDeflateには既存実装を使った。 [ZIPの仕様](https://pkware.cachefly.net/webdocs/casestudies/APPNOTE.TXT)・[libzipのデータ源](https://libzip.org/documentation/zip_source_function/)

## 同じ材料を使った比較

- **両側を展開。** libzipで唯一の `stop_times.txt` を選び、サイズとCRCを確認してから通常のMizume比較器を呼ぶ。
- **片側を展開。** 同じライブラリで右を展開し、左の復号済みバイトを比較器の標準入力へ渡す。親が両プログラムの終了値を確認するまで集計を保持する。
- **両側を直接読む。** 同じMizumeのLLVMと既存の二入力行カーソルを使う。左右は別々のデコーダを持ち、読み進める側の窓だけ補充する。借用と出力の確定は既存の規則を使う。
- **Rustの直接比較。** 固定した比較器でRawzipの読み取りを開き、flate2で復号する。三つのMizume経路と同じシステムzlibを使い、選択したメンバーのサイズとCRCを終端まで確認する。 [Rawzipの読取りと検証](https://docs.rs/rawzip/0.5.3/rawzip/guide/reading/)

macOS arm64で予熱後に各版を交替して7回測り、公開ZIP三版のSHA-256と、すべての試行で独立に求めた4集計値を照合した。CPU時間は子プロセスの合計。経過時間はZIPの処理開始から集計完了まで。一時展開は展開済みCSVの合計バイト数で、ファイルシステムへの物理書込み量とは区別する。二つを同時に実行する片側展開で、プロセス全体のピーク常駐量は測っていない。 [版・入力・各試行](../measurements/gtfs/archive-inputs/results.json)

| 比較 | 実行経路 | CPU秒 | 経過秒 | 一時展開 |
| --- | --- | ---: | ---: | ---: |
| 隣接二版 | 両側を展開 | 1.277 | 1.338 | 259,788,653 B |
| 隣接二版 | 片側を展開 | 1.266 | 1.206 | 129,985,578 B |
| 隣接二版 | 両側を直接読む | 1.198 | 1.200 | 0 B |
| 隣接二版 | Rustの直接比較 | 1.099 | 1.101 | 0 B |
| 離れた二版 | 両側を展開 | 1.231 | 1.283 | 239,163,198 B |
| 離れた二版 | 片側を展開 | 1.219 | 1.159 | 109,360,123 B |
| 離れた二版 | 両側を直接読む | 1.158 | 1.160 | 0 B |
| 離れた二版 | Rustの直接比較 | 1.015 | 1.016 | 0 B |

一時展開をなくせる。片側を展開する方式と二入力直接の経過時間は同程度で、Rustの直接比較のCPU時間は約8〜12%短かった。Rust対照はアーカイブ長と展開量、対象のCRCを検査する。Mizume側の累計読取上限と、libzipによる全体の整合性検査は適用していない。順位は固定した正常入力での観測。

## 読取上限と失敗時の出力

試作は一つの通常ファイル記述子を保持し、ライブラリの位置指定と読取りを配下で処理する。圧縮側では索引や再読込みを含め、`pread` が返した累積バイト数に上限を設ける。展開側には行カーソルが消費できる量の上限がある。OSのキャッシュより下で物理的に読み込んだ量は個別に計測していない。隣接二版の圧縮側読取りは17,394,362と17,411,254バイト。各側に17,411,254バイトを許すと合格し、1バイト少ない場合は結果を出さず拒否した。小さな試験用ZIPでは索引探索と本体取得が同じ部分を読むため、実読取りはアーカイブ長を上回った。

選択したメンバーが無い場合と重複した場合を拒否した。左右を一つずつ、CRCだけが終端で不一致になる入力に替えると、どちらも集計を出さなかった。同じ読み取りを `line-mask` に接続して80,000行を処理し、遅いエラー時は既存の宛先を保ち、標準出力に向けた場合は0バイトだった。両入力が成功して初めて確定した。先頭のCSVヘッダーと終端CRCの両方を壊した入力では、左右のどちらでもヘッダーの診断により打ち切った。正常時は各側約647 kB、早期停止では約74 kBの圧縮データを読んだ。 [libzipのEOFと失敗の区別](https://libzip.org/documentation/zip_fread/)・[読取りと出力の試行](../measurements/gtfs/archive-inputs/results.json)

現段階では調査枝に保管する。片側展開で収まる利用条件では、既存CLIとZIPライブラリを接続できる。両側の即時中止や展開領域なしの運用が必要な場合は、読取りの境界を共用する価値がある。今回の直接版は、通常の発行で検査したLLVMへ実験用ランタイムを再リンクした。採用する場合は、アダプターと静的依存を発行対象に含め、圧縮側・展開側の上限とアーカイブの不整合を区別して左右を診断する。索引の件数やメモリも、圧縮バイト数とは別の上限として扱う。入力のSHA-256は測定対象を固定する条件。実行時のCRCは選択メンバーの整合性を調べる。

## 再現

[停車時刻比較の入力](GTFS_STOP_TIME_DIFF.md#再現) と [libzip 1.12.1の配布物](https://libzip.org/download/) を使う。配布物のSHA-256と計測したツールは [観測](../measurements/gtfs/archive-inputs/results.json) に記録した。以下は研究枝のルートで実行する。 `ZIP_SOURCE` は展開したlibzipのディレクトリ。計測ではmacOSのzlibをリンクした。

```sh
work="$(mktemp -d)"
repo="$PWD"
cmake -S "$ZIP_SOURCE" -B "$work/libzip" \
  -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF \
  -DBUILD_DOC=OFF -DBUILD_EXAMPLES=OFF -DBUILD_REGRESS=OFF -DBUILD_TOOLS=OFF \
  -DENABLE_COMMONCRYPTO=OFF -DENABLE_OPENSSL=OFF -DENABLE_GNUTLS=OFF \
  -DENABLE_BZIP2=OFF -DENABLE_LZMA=OFF -DENABLE_ZSTD=OFF
cmake --build "$work/libzip" --target zip

git worktree add --detach "$work/mizume" ca4a532979179fb0f32bd223fa2f73b45c8aba0e
CARGO_TARGET_DIR="$work/compiler" cargo build --release --locked \
  --manifest-path "$work/mizume/Cargo.toml"

mkdir "$work/control"
git archive 543a3e763deed62a999fa5e0dd6d1dd453a7809a benchmarks/files/projection_rust |
  tar -xf - -C "$work/control" --strip-components 3
patch -d "$work/control" -p1 < "$repo/benchmarks/files/gtfs_archive_input/rust-control.patch"
CARGO_TARGET_DIR="$work/rust" cargo build --release --locked \
  --manifest-path "$work/control/Cargo.toml" --bin gtfs-stop-time-diff-rust

python3 -m benchmarks.files.gtfs_archive_input.replay \
  --before "$MBTA_20250521" --adjacent "$MBTA_20250522" --distant "$MBTA_20261120" \
  --compiler "$work/compiler/release/mizume" \
  --rust "$work/rust/release/gtfs-stop-time-diff-rust" \
  --include "$ZIP_SOURCE/lib" --libzip-build "$work/libzip"
```

再現後は `git worktree remove "$work/mizume"` で固定版の作業ツリーを外し、`$work` に作った結果とビルド出力を整理できる。
