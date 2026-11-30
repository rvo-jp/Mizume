# gtfs-stop-times
<!-- authority: unknown -->

GTFSの `stop_times.txt` から、便ID、停車順、停車位置ID、到着・出発時刻を照合用の行に変換します。ヘッダーから列を名前で解決し、入力順で出力します。経過秒を整数で出し、24時以降の値と時刻の欠落を保持します。 [GTFSの時刻の定義](https://gtfs.org/documentation/schedule/reference/#field-types)

```sh
gtfs-stop-times stop_times.txt observations.tsv
gtfs-stop-times - - < stop_times.txt
```

各行は6列のタブ区切りです。先頭の `stop` に続いて、CSVの引用に従って二重引用符で囲んだ便ID、停車順の整数、同じ引用規則の停車位置ID、到着・出発の経過秒を出します。欠落した時刻は空欄、`00:00:00` は `0` になります。停車順は符号なしの入力からDuckDBの符号付き32ビットの範囲に収め、経過秒は符号付き64ビットのマイクロ秒に換算できる範囲を検査します。

CSVのUTF-8、引用、列数、LFまたはCRLFを検査します。上限は入力1 GiB、一行1 MiB、出力4 GiB。全入力が成功してから出力ファイルを置換するか標準出力に送ります。内容の誤りは終了値65で、最初の問題を標準エラーにJSONで返します。診断のレコード番号はヘッダーを1とします。便と停車位置の参照や、運行日を個々の暦の日付へ変換する処理は利用側で扱います。 [共通の入出力診断](../../stdlib/README.md#file_status)・[DuckDB取込との照合](../../docs/studies/GTFS_CALENDAR_INGEST.md#停車時刻の経過秒を照合する)

## ビルド

開発版の処理系をビルドし、リポジトリのルートから実行します。保存した出力、診断、入力と出力ファイルの保持を発行前に照合します。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/stdlib/text.spg.json" "$repo/stdlib/io.spg.json" "$repo/stdlib/numeric.spg.json" \
  "$repo/apps/gtfs-stop-times/stop-times.component.json" "$work/"
(
  cd "$work"
  "$repo/target/release/mizume" call stop-times.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"stop-times.component.json"}],"output":"gtfs-stop-times","receipt":"summary"}'
)
```

[構造コンポーネントと発行条件](stop-times.component.json)
