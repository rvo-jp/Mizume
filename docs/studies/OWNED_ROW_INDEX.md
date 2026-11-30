# 別のファイルを読む間に行のキーを所有する
<!-- authority: agent -->

`gtfs-route-count` は、実データの `trips.txt` と `stop_times.txt` を照合し、指定した路線の停車時刻件数を返す。最初に全便の `trip_id` と路線の一致を保持し、次に全停車時刻で `trip_id` の参照を調べる。五版の便ファイルはすべて順不同で、既存の容量を前提とするキー別集計では足りなかった。CTAでは停車時刻も順不同だった。 [CLIの使い方](../../apps/gtfs-route-count/README.md)・[便と停車時刻の仕様](https://gtfs.org/documentation/schedule/reference/#stop_timestxt)

## 構築、所有、照会

所有するキーをコピーできる地点を一回の読み取りに限定する。続く処理から見える索引は不変で、その範囲を抜けると解放する。借用ビューや索引を所有状態に保存する式は型検査で拒否する。キー本体と件数の上限は別に指定する。範囲外でもファイルの保持条件を守る。

- **順序と失敗。** ファイルの読取り、クローズ、EOF条件が成立した時点でキーを整列して重複を検出する。停車時刻側は対象外の路線も含めて外部キーを照合する。成功時にだけ標準出力に件数が出る。
- **保持するデータ。** 便キーのバイト列と真偽値だけを所有する。最大262,144件、キー本体の合計8 MiB。割り付ける索引領域は64ビット環境で件数あたり16バイトとキー容量の和、および小さな管理領域。行の読取り窓は別に管理する。ヒープソートの作業領域は固定で、照会は二分探索を使う。同じ便が連続する場合は直前に見つけたエントリを再利用する。
- **入力形式。** GTFSは欄内のタブ、CR、LFを禁止するため、物理行を使い、その行のCSV形式と列数を検証できる。前の行までに確定したヘッダー情報を使って投影を一度計算し、同じ正規化済み行からキーと路線IDを読む。末尾のCRを除いた範囲、引用、最初の行のBOMの扱いを共有する。 [GTFSのファイル要件](https://gtfs.org/documentation/schedule/reference/#file-requirements)・[SPG操作](../PROTOCOL.md#行のキーを所有する索引を構築する)

独立レビューで、CRLF行の最後にある路線IDを数えない不具合を確認した。キーと路線判定が同じ正規化済み行を借りる形に直した。発行は、引用あり・なし、空欄、欄内の禁止文字、重複、不明な外部キー、入力保持を検査する。読み取り窓を7バイトに設定した場合も同じ20条件を通した。別の実行確認では、CRを含みLFを除く物理行が1 MiBの入力を受理し、1バイト超過した入力は集計を出さずに拒否した。

## 原本と比較の条件

原本のZIP、展開後の入力、測定の生値と配布条件は用途が異なる。原本は配布者から取得し、版をSHA-256で照合する。Python標準のCSVパーサで各版を別に読み、すべてのキーと件数を求めた。 [MBTAの公開アーカイブ](https://github.com/mbta/gtfs-documentation/blob/master/reference/gtfs-archive.md)・[シカゴ交通局の配布](https://www.transitchicago.com/developers/gtfs/)・[King Countyを含むWashington州の配布一覧](https://data.wsdot.wa.gov/gtfs/list.html)

| 入力 | 便ID数 | 停車時刻の行数 | 路線の件数 |
|---|---:|---:|---:|
| MBTA 2025-05-21、Red | 105,498 | 2,760,648 | 69,426 |
| MBTA 2025-05-22、Red | 105,945 | 2,763,654 | 69,426 |
| MBTA 2026-11-20、Red | 89,594 | 2,335,272 | 51,448 |
| CTA、Red | 55,492 | 3,161,340 | 71,808 |
| King County、102615 | 31,454 | 1,099,791 | 24,176 |

四つの直接実装を比較した。Mizumeの二版は同じ索引と同じ容量を使う。最初はCSV境界の走査で得た情報を現在行の更新に渡し、最終版はGTFSの改行規則を利用して物理行から一回だけ解析する。Rustは同じ検査範囲に独立したパーサーを実装し、標準のハッシュマップと整列済み配列を切り替える。Rust版も直前の便を再利用し、同じキー数と保持バイト数の上限を課す。内部のメモリ配置は各実装のものを使う。各版で保存した実行条件の終了値、標準出力、標準エラーと入力保持を照合してから、展開済みの同じ原本で実行した。 [Rust対照](../../benchmarks/files/projection_rust/src/bin/gtfs-route-count-rust.rs)

## 実測と採用

macOS arm64のApple M1で、各方式を準備運転1回、本計測7回、順序を交替して実行した。CPU時間は子プロセスのユーザー時間とシステム時間の合計で、ZIP展開とビルド・発行を含めない。表の時間・ピーク常駐メモリはいずれも中央値。 [原本と展開ファイルのSHA-256・計測値・検証結果](../measurements/gtfs/owned-row-index/results.json)

| 入力 | CSV境界と索引 CPU | 物理行と索引 CPU | Rustハッシュ CPU | Rust整列索引 CPU | Mizume / Rustハッシュの常駐量 |
|---|---:|---:|---:|---:|---:|
| MBTA 2025-05-21 | 445 ms | 383 ms | 335 ms | 341 ms | 3.97 / 9.75 MiB |
| MBTA 2025-05-22 | 445 ms | 382 ms | 335 ms | 339 ms | 3.97 / 9.77 MiB |
| MBTA 2026-11-20 | 377 ms | 323 ms | 285 ms | 288 ms | 3.55 / 9.47 MiB |
| CTA | 467 ms | 421 ms | 404 ms | 414 ms | 2.92 / 5.66 MiB |
| King County | 190 ms | 162 ms | 142 ms | 142 ms | 2.16 / 5.28 MiB |

物理行にするとCSV境界を使う版よりCPU時間が約10〜15%減った。Rustハッシュ版と比べると約4〜14%多く、ピーク常駐メモリは約48〜59%少なかった。入力の偏りと実装の内部配置が結果に含まれる。別の切り分けでは、同じネイティブ処理で索引の直前ヒットを再利用すると、MBTAとCTAで約39〜40%のCPU時間を省けた。検索を無効にした測定も行い、検索部分の費用を見るために用いた。検索無効の結果は件数が変わる。

整列した射影を作る既存の構成も比較した。ネイティブの正規化器で両表から便キーを切り出し、便を整列する。停車時刻は順序を確認し、必要な場合だけ `sort` に渡す。従来の `fold_line_pair` は二つの射影を読んで同じ参照検査と件数集計を行う。下表の一時ファイル量は併合に残った射影を実ファイルで計測した値で、ソート中だけ存在したファイルの上乗せは含まない。 [対照の再現手順とソース](https://github.com/rvo-jp/Mizume/tree/9fb898a8aeacd2273e704c7dd33f06181228b0e4/benchmarks/files/owned_index_control)

| 入力 | 整列・併合の経過時間 | 直接の経過時間 | 整列・併合の中間ファイル量 | 直接の中間ファイル量 |
|---|---:|---:|---:|---:|
| MBTA 2025-05-21 | 430 ms | 388 ms | 27,164,935バイト | 0 |
| CTA | 1,579 ms | 433 ms | 88,308,188バイト | 0 |

索引は二つの入力が任意順でも受理でき、一時領域の追加を避けられるため採用した。キーを所有する意味論は、保持するデータと寿命を明示できる範囲に留めた。最大件数より大きいデータはこのアプリの上限を超える。並び替えの工程は、索引に収まらない実データが優先案件になったときの対照として残す。

## 再現

1. 原本を記録のSHA-256で照合し、`trips.txt` と `stop_times.txt` を作業ディレクトリに展開する。
2. 記録の `physical_projection.component_commit` で、[CLI手順](../../apps/gtfs-route-count/README.md#ビルド)に従い成果物を発行する。同じ手順を `bounded_cached.component_commit` で実行すると、境界走査を使う対照を発行できる。
3. Rust対照を `cargo build --manifest-path benchmarks/files/projection_rust/Cargo.toml --release --locked --bin gtfs-route-count-rust` でビルドする。両実装へ同じ順序で `trips.txt stop_times.txt ROUTE_ID` を渡す。Rustは環境変数 `MIZUME_CONTROL_INDEX=hash` または `sorted` で索引を選ぶ。独立したPythonの検査では `csv.DictReader` を使い、`trip_id` ごとの `route_id` を求めて、停車時刻の全参照と出力件数を照合する。
4. 発行物を使い、`python3 -m benchmarks.native.portable_file_clis --binary /path/to/mizume --components` で全アプリの保存済みネイティブ条件を検査する。macOS arm64、Rosetta x86_64、Debian aarch64で29アプリ、各414条件を確認した。DebianではMBTAとCTAの実データも同じ件数になった。GNU/Linuxの最小対応Rust 1.89とClang 19.1.7でビルドした。

macOSの回帰検査はRust 99件、Python 551件が合格した。初回のPython全体実行ではLZ4の合成判定が一件中断した。該当試験を単独で現行候補3回・基準版1回再実行し、すべて合格した。別のビルドや試験を並行させずに再実行した全551件も合格した。

## 検査済みの路線を後続工程へ渡す

同じ索引と行の規則を用いる `--emit csv` を追加した。集計は従来の指定で実行でき、一時出力を開かない。CSVモードは停車時刻側のヘッダーと指定路線の全行を元の順序・列・バイト列で保持し、不正な行が残っていないことを確認してから標準出力へ送る。出力するかどうかの判断と便の参照検査を分けているため、選択外の行に未知の便IDがあっても検出する。

公開フィード5版で、PythonのCSVパーサーから求めた選択行の元バイト列とSHA-256が一致した。生成したCSVをDuckDB 1.4.4で読み、各行の `trip_id` を元の便表と照合すると、五版すべてで集計の件数と一致し、対象外の路線は0件だった。MBTAの便表ではDuckDBの形式自動判定が引用欄中のカンマを列と解釈した。照合では `read_csv` の `delim=','`、`quote='"'`、`escape='"'` を指定し、全欄を文字列で読んだ。 [実データの結果](../measurements/gtfs/owned-row-index/route-export.json)・[DuckDBのCSV設定](https://duckdb.org/docs/1.4/data/csv/overview)

CTAの全3,161,340データ行の後ろに、未登録の便IDを含む一行を追加した。出力は0バイトで、終了値65とレコード3,161,342の診断が返った。受け手が先に閉じたパイプでは終了値74を確認した。CSV出力を加えた版では、集計でも同じパイプ切断の扱いを使う。読み取り窓7バイトでも全27条件を通過した。

再現には元の二表を展開し、[発行手順](../../apps/gtfs-route-count/README.md#ビルド)で得たコマンドを次のように使う。

```sh
gtfs-route-count --emit csv trips.txt stop_times.txt Red > selected.csv
```

```sql
SELECT count(*) AS rows,
       count(*) FILTER (WHERE t.route_id IS DISTINCT FROM 'Red') AS other_route
FROM read_csv('selected.csv', header=true, all_varchar=true, delim=',', quote='"', escape='"') AS s
LEFT JOIN read_csv('trips.txt', header=true, all_varchar=true, delim=',', quote='"', escape='"') AS t
ON s.trip_id = t.trip_id;
```

macOS arm64、Rosetta x86_64、Debian aarch64で、29アプリの保存条件をそれぞれ421件確認した。

## コピーした停留所名を次の処理で借りる

`gtfs-stop-names` は `stops.txt` のキーと停留所名のCSVバイト列を別々の上限内で所有し、停車時刻に名前を付ける。索引の検索結果はその行に束縛し、登録の有無と値を一回の検索から得る。空の値と未登録を区別し、名前の引用とエスケープを保ったまま次のCSV欄へ書ける。終了条件から検索結果を読める試作上の不備は、行の終了と一緒に束縛を取り除く規則で修正した。借用を範囲外に持ち出す編集は確定前に拒否される。 [操作仕様](../PROTOCOL.md#行のキーを所有する索引を構築する)・[発行と利用](../../apps/gtfs-stop-names/README.md)

路線のCSV出力を標準入力で受け、同じ公開フィード5版について、元の各行の順序と追加した名前をPython標準のCSVパーサーから求めた結果と照合した。DuckDBで生成したCSVと `stops.txt` を `stop_id` で照会し、名前の相違は全版で0件。CTAでは71,808行、5,016,883バイトを出力した。名前付き出力は終盤の未登録参照で以前の内容を保つ。新旧の真偽値索引を同じ路線集計で比べると、MBTAとCTAのCPU時間の中央値の差はともに約0.3%だった。 [照合結果と計測値](../measurements/gtfs/owned-row-index/stop-names.json)

前段も含めた発行には、それぞれの終了値を確かめる。CRCだけを変更した32バイトのCSVのgzip入力では、展開側がCSVを全部送り、終了値1を返した。後段は行の照合を終えて0を返し、直接指定された宛先を更新した。同じファイルシステムに結果を保持し、両段が0の場合だけ宛先を置き換える対照では、CRC失敗時に以前の宛先を保ち、両段に成功したときにだけ発行した。異なるコマンドの終了値と一つの公開先を結び付ける場合の条件として記録する。 [パイプライン全体の保持条件](STREAM_TRANSFORMATION.md#標準入出力で処理をつなぐ)

Bashでは、宛先と同じファイルシステムの作業先を選び、`pipefail` で両段を一つの確定条件にできる。通常終了した場合だけ `mv` へ進む。

```bash
(
  set -eu
  set -o pipefail
  output=./departures.csv
  stage=$(mktemp -d "$output.mizume.XXXXXXXX")
  trap 'rm -f "$stage/result.csv"; rmdir "$stage"' EXIT
  gzip -dc selected.csv.gz | gtfs-stop-names stops.txt - "$stage/result.csv"
  mv -f "$stage/result.csv" "$output"
)
```

macOS arm64、Rosetta x86_64、Debian aarch64で、30アプリの保存条件を432件ずつ確認した。macOSのRust全99件・Python全552件、RosettaとDebianの関連86件ずつ、AddressSanitizerとUndefinedBehaviorSanitizerを使った索引試験2件も合格した。
