# 順不同の停車時刻表を検査済みの射影から比較する
<!-- authority: agent -->

GTFSのファイル要件はCSVの形式を定める。現行の整列済み比較が求めるファイル全体のキー順は、外部提供者のファイルで確かめる必要がある。2026年11月30日に取得したシカゴ交通局のデータは3,161,340行で、隣り合うキーが逆行する箇所が4,834件あった。ファイルの139行目でMizumeの整列済み比較が拒否した。同日に取得したKing Countyの1,099,791行は整列済みだった。 [シカゴ交通局の配布](https://www.transitchicago.com/developers/gtfs/)・[Washington州の配布情報](https://data.wsdot.wa.gov/gtfs/list.html)・[原本のSHA-256](../measurements/gtfs/unsorted-stop-time-diff/results.json)

## 合成方式

`gtfs-stop-times` の既存経路で、両方のCSVを全件検査し、型と引用を正規化したTSVへ射影する。DuckDBとの照合で使うソート方法を共有し、Cロケールで引用された便IDと数値の停車順を使って等しい順序に並べる。射影では便IDと停車位置IDを一意な引用表現で出す。引用された便IDの並びと元の便IDの並びが異なる場合も、両入力が同じ順で並ぶため比較件数は変わらない。差分件数はひとつずつ読み、同じキーの重複は、元の入力順の2件目を報告して失敗する。

新規の言語操作や新規依存を加えず、既存のネイティブCLIとシステムの `sort` を使う。Pythonは起動、後片付け、整列済みの射影の併合を担う。標準出力は両側の処理と後片付けの成功後に一行だけ返す。

```sh
python3 -m benchmarks.files.gtfs_calendar.compare_unsorted \
  --projector "$projector" --scratch "$scratch_directory" before/stop_times.txt after/stop_times.txt
```

`sort` は `-S 64M` と専用の一時領域を使う。両方の入力が順不同の場合、元の射影2件、整列済みの射影2件、およびソート中の一時ファイルに必要な空き領域を用意する。64Mはソートのバッファ設定であり、常駐量やディスク全体の強制上限には使わない。最後の比較に残った射影はCTAの対照で合計543,853,192バイト。すでに整列している入力では整列結果の複製を省く。

## 作業領域と速度

macOS arm64の3回の中央値。初回は予熱とし、三方式の実行順を変えた。比較処理のディレクトリにある通常ファイルの大きさを40 ms間隔で足した。

| 対象 | 方式 | 実時間 | 観測した一時領域 |
| --- | --- | ---: | ---: |
| King County | ネイティブの整列済み比較 | 0.48秒 | 0 |
| King County | 検査・整列を合成 | 2.63秒 | 82.8 MiB |
| CTAの改訂対照 | 検査・整列を合成 | 10.56秒 | 647.1 MiB |

整列済みの利用条件では一走査の経路を使う。順不同の入力には一時領域を使う合成を追加し、新しい言語操作は必要になった段階で評価する。ソートが一部を出してから失敗した対照と、取込中の割込みでも標準出力を発生させず、一時領域を片付けた。 [試行と容量](../measurements/gtfs/unsorted-stop-time-diff/results.json)

## 実入力と失敗時の検証

- CTAの原本と、ヘッダーを保って先頭のデータ50,000行を末尾へ移した入力では、3,161,340件が一致した。
- CTAの原本と、初回データの停車位置IDを変更し、2件目を削除し、他の便IDで新規キーを1件加えた入力では、一致3,161,338件、値の変更・削除・追加が各1件だった。
- King Countyの原本を両側に渡すと、整列済みのネイティブ比較と同じ1,099,791件が一致した。
- 引用、数値2と10、欠落と0秒、同一キーの別表記、遅い不正入力、ファイル容量制限による射影失敗で比較した。失敗時は集計を出さず、専用領域を片付けた。
- Debian arm64で公開した実装と同じ入力のSHA-256から再生し、両提供者で原本どうしの件数と9件の取込関連試験を確認した。

原本の配布URLは更新される。観測したファイルを記録のSHA-256で確認する。CTAの改訂対照は、便ID `92275546048` の停車順16の `stop_id` を `Mizume known changed stop` に変え、同じ便の停車順17を削除し、変えた停車順16の行を便ID `Mizume-unique-reference-trip` で末尾に加えた。この入力や一時射影はGitに保存しない。

## 固定したアーカイブと容量上限で比較する

Mobility DatabaseのCTAアーカイブから四つの版を取得した。2026年11月11日版のZIPと `stop_times.txt` は、上記で配布元から取得した資料と同じSHA-256だった。四版とも未加工の `stop_times.txt` を整列済み用のCLIへ渡すと、キーの逆行で拒否された。4月と11月では比較キーが一件も共通しなかった。1月と2月ではファイルのSHA-256と長さが違う一方、比較が対象とする2,996,069件のキーと値が一致した。原本そのものの一致、指定した欄の一致、版をまたぐ便IDの継続は、利用側で扱う条件が異なる。 [CTAのアーカイブ一覧](https://mobilitydatabase.org/feeds/gtfs/mdb-389)・[四版の固定URL・ハッシュと件数](../measurements/gtfs/unsorted-stop-time-diff/bounded-staging.json)

既存のMizumeの検査済み射影に元のレコード番号を付け、安定ソートで順序を整えた。一方の入力を確定してから生の射影を削除し、必要に応じてソートの途中と整列後の段階をLZ4で圧縮する。元のパスを後で置き換えても、重複の診断は検査したレコードの番号を返す。両側の復号、整列、圧縮の終了まで確認して集計を返す。CSVの不正、圧縮データのチェックサム不一致、全バイトを出した後の終了値の異常、圧縮を外した旨の警告、期限、割込みを試し、集計を出さずに作業領域を片付けた。 [実装と異常時の検査](https://github.com/rvo-jp/Mizume/tree/724009a8ee7590a7b22c5adb68f8ee5867126589/benchmarks/files/gtfs_calendar)

### 作業領域を実際に制限した場合

Debian 13 arm64で、専用のExt4ボリュームを作業先にした。384 MiBのイメージでは初期の空きが約346 MiB。4月と11月の原本は圧縮して段階を保持する試作と、元のCSVを独立に読みSQLiteで比較する対照が同じ集計を返した。既存の合成は入力射影二件を同時に置けず、集計を出さずに止まった。

11月版に変更・削除・追加を一件ずつ加えた対照では、同じ領域で圧縮版が完走し、圧縮しない二方式は領域不足で止まった。行を50,000件移した固定MBTA版の2,760,648件も圧縮版で一致した。256 MiBのイメージでは初期の空きが約226 MiB。11月版の変更対照で圧縮版は集計を出さず、4月と11月の原本ではSQLiteが完走した。正常時と異常時の両方で、専用領域の一時ファイルは残らなかった。 [容量、各条件と件数の記録](../measurements/gtfs/unsorted-stop-time-diff/bounded-staging.json)

### 時間と容量の選択

同じDebian環境で1月と2月を使い、各方式を予熱一回、本計測三回実行した。順序を交替し、元のCSVをSQLiteで独立に読み取って得た4集計を全試行で照合した。一時領域は専用ディレクトリのファイル長を20 ms間隔で加算した。表はその観測最大値と時間の中央値。容量の強制は前節の試験で行った。

| 比較方式 | 実時間 | CPU時間 | 一時領域の観測最大値 |
| --- | ---: | ---: | ---: |
| 既存の射影と整列 | 6.90秒 | 7.69秒 | 534.5 MiB |
| 元行番号を保持、圧縮なし | 8.70秒 | 9.49秒 | 457.3 MiB |
| ソートと中間結果をLZ4で圧縮 | 10.25秒 | 11.93秒 | 270.6 MiB |
| 独立CSVとSQLiteのキー | 28.16秒 | 28.15秒 | 212.7 MiB |

既存方式は余裕がある作業先で最短だった。圧縮版は、照合に使った入力では約半分の観測領域で動く。さらに狭い領域を優先する場合はSQLiteの対照も選べる。実装と比較は研究枝で取得できる。現段階で観測した条件は既存の整列器とDBで扱えるため、整列操作や圧縮器をMizume本体に追加する判断は保留した。 [各試行と各ツールのハッシュ](../measurements/gtfs/unsorted-stop-time-diff/bounded-staging.json)

### 再現

前掲の固定URLとSHA-256を使って取得し、Pythonの `zipfile` で `stop_times.txt` を取り出す。処理系は記録のコミットでビルドし、通常の手順で `gtfs-stop-times` を発行する。容量を確認する場合は、入力ファイルを外に置き、容量制限した作業先の内側を `--scratch` に指定する。Debianの測定はGNU sort 9.7、LZ4 1.10.0、Pythonが使うSQLite 3.46.1で行った。 [アプリのビルド](../../apps/gtfs-stop-times/README.md#ビルド)・[データの入手先](../measurements/gtfs/unsorted-stop-time-diff/bounded-staging.json)

```sh
git fetch origin research/bounded-stop-sort
git worktree add --detach "$comparison_source" 724009a8ee7590a7b22c5adb68f8ee5867126589
(
  cd "$comparison_source"
  python3 -m benchmarks.files.gtfs_calendar.check_bounded_sort "$projector" "$(command -v lz4)"
  python3 -m benchmarks.files.gtfs_calendar.compare_bounded --codec lz4 \
    --projector "$projector" --scratch "$scratch" "$before_csv" "$after_csv"
  python3 -m benchmarks.files.gtfs_calendar.measure_bounded_sort \
    "$projector" "$(command -v lz4)" "$january_csv" "$february_csv" \
    --scratch "$normal_scratch" --trials 3 \
    --expect '{"matched":2996069,"changed":0,"left_only":0,"right_only":0}'
)
```
