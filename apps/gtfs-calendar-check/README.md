# gtfs-calendar-check
<!-- authority: unknown -->

GTFS Schedule の `calendar_dates.txt` を、DuckDB などへの取込前に検査する。拡張子が `.csv` のファイルも同じように読める。入力は UTF-8 のCSVで、先頭のBOM、LF・CRLF、正しい引用を許す。 [GTFS Schedule の列定義](https://gtfs.org/documentation/schedule/reference/#calendar_datestxt)

```sh
gtfs-calendar-check calendar_dates.txt
gtfs-calendar-check - < calendar_dates.txt
gtfs-calendar-check --emit csv - < calendar_dates.txt > checked/calendar_dates.txt
gtfs-calendar-check --emit standard mbta/calendar_dates.txt > checked/calendar_dates.txt
```

既定の件数報告と `--emit csv` では、先頭のレコードに `service_id`、`date`、`exception_type` を一つずつ指定する。列順は任意。全モードで、各データレコードの空のサービスID、ID内のタブと改行、不正な日付、`1`・`2` 以外の例外種別を拒否する。日付は西暦0001〜9999年の8桁 `YYYYMMDD` とし、月の日数とうるう年を確認する。ヘッダーだけの入力は許す。

既定の件数報告が成功すると、標準出力へ件数を一行で返す。

```json
{"records":74885,"error":null}
```

不正な入力では終了値65で、最初の診断を標準エラーへ一行で返す。レコード番号はヘッダーを1として数え、引用内の改行は番号を増やさない。

```json
{"error":"invalid_date","record":2}
```

入力上限は1 GiB、論理レコードの上限は1 MiB。ファイルを開けない場合は終了値74を返す。読み取りの失敗、上限超過、空の入力では `record` は `null`。引数の誤りは64。 [共有するCSVの診断](../../stdlib/README.md#csv_records)・[読み取りの診断](../../stdlib/README.md#file_status)

`--emit csv` は入力を読みながら検査し、一時ファイルにためる。すべての検査が通った後で、BOM、引用、改行を含む検査済みの元のバイト列を標準出力へ送る。入力が不正なら、先に検査を通った部分も出力せず、同じレコード診断を返す。このモードの読み取り・書き込みの失敗は `io_failed` を返す。既定の `--emit report` は件数を返す。

`--emit standard` は追加列があるフィードを、標準の3列を受け取る取込先に渡すためのモード。`service_id`、`date`、`exception_type` を列名で特定し、この順で出力する。3列の値と引用を保持し、出力する改行はLFにそろえる。追加列も含めてCSVの文法・文字コード・列数を検査する。必須列の欠落や重複、途中の不正で標準出力は空のままになる。

## 取込に組み込む

取込が完了するまで変更しない作業用フィードを用意し、検査の成功を取込の条件にする。下記の `feed` は展開済みフィード、`new_database` は新しいデータベースのパス。

```sh
gtfs-calendar-check "$feed/calendar_dates.csv" &&
  gtfs-to-duckdb --require-dependencies -- "$new_database" "$feed"/*.csv
```

このCLIはカレンダー例外のヘッダーと個々の値を検査し、入力ファイルを読み取り専用で開く。`(service_id, date)` の一意性、他の表との参照整合性、データベースの確定は取込側が担当する。取込側が部分的な更新を残し得る場合は、新しいデータベースを用意し、取込の成功後に利用側へ引き渡す。 [独立した取込処理での確認](../../docs/studies/GTFS_CALENDAR_INGEST.md)

パイプや変更される入力には `--emit csv` を使い、終了値0を確認してから、出力した作業用ファイルを取込側に渡す。シェルのリダイレクト先は新しいファイルにする。これにより、検査時と取込時で入力元を読み直す間の取り違えを避けられる。

`holiday_name` など、受け入れ先が扱わない列を持つ入力は、`--emit standard` で検査した出力を作業用フィードに置ける。他のGTFS表の拡張には、それぞれの取込条件が適用される。 [MBTAが公開するフィードの仕様](https://github.com/mbta/gtfs-documentation/blob/master/reference/gtfs.md)

## ビルド

[開発版のビルド](../../README.md#開発版の取得とビルド)後、リポジトリのルートで実行する。保存した診断、終了値、ファイルの状態を照合し、条件を満たした実行ファイルを生成する。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/stdlib/text.spg.json" "$repo/stdlib/io.spg.json" "$repo/stdlib/numeric.spg.json" "$repo/apps/gtfs-calendar-check/calendar.component.json" "$work/"
(
  set -eu
  cd "$work"
  "$repo/target/release/mizume" call calendar.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"calendar.component.json"}],"output":"gtfs-calendar-check","receipt":"summary"}'
  printf 'service_id,date,exception_type\ns,20240229,1\n' > calendar_dates.txt
  ./gtfs-calendar-check calendar_dates.txt
)
```

[構造コンポーネントと発行条件](calendar.component.json)・[境界条件の試験](../../benchmarks/files/test_gtfs_calendar_check.py)
