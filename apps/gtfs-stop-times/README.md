# gtfs-stop-times
<!-- authority: agent -->

GTFSの `stop_times.txt` を照合用の行に変換し、整列済みの二つの表を比較できます。行の変換では、便ID、停車順、停車位置ID、到着・出発時刻を取り出します。ヘッダーから列を名前で解決し、入力順で出力します。経過秒を整数で出し、24時以降の値と時刻の欠落を保持します。 [GTFSの時刻の定義](https://gtfs.org/documentation/schedule/reference/#field-types)

```sh
gtfs-stop-times stop_times.txt observations.tsv
gtfs-stop-times - - < stop_times.txt
```

各行は6列のタブ区切りです。先頭の `stop` に続いて、CSVの引用に従って二重引用符で囲んだ便ID、停車順の整数、同じ引用規則の停車位置ID、到着・出発の経過秒を出します。欠落した時刻は空欄、`00:00:00` は `0` になります。停車順は符号なしの入力からDuckDBの符号付き32ビットの範囲に収め、経過秒は符号付き64ビットのマイクロ秒に換算できる範囲を検査します。

CSVのUTF-8、引用、列数、LFまたはCRLFを検査します。上限は入力1 GiB、一行1 MiB、出力4 GiB。全入力が成功してから出力ファイルを置換するか標準出力に送ります。内容の誤りは終了値65で、最初の問題を標準エラーにJSONで返します。診断のレコード番号はヘッダーを1とします。便と停車位置の参照や、運行日を個々の暦の日付へ変換する処理は利用側で扱います。 [共通の入出力診断](../../stdlib/README.md#file_status)・[DuckDB取込との照合](../../docs/studies/GTFS_CALENDAR_INGEST.md#停車時刻の経過秒を照合する)

## 整列済みの二つの表を比較する

```sh
gtfs-stop-times --mode compare before/stop_times.txt after/stop_times.txt
```

キーは `trip_id` の文字列と `stop_sequence` の整数。両方のファイルを、UTF-8 バイト順の便ID、その中で数値の停車順の昇順に並べてください。列順や引用の有無、数値の先頭のゼロ、CRLF と LF の違いは件数に影響しません。同じキーについて、停車位置IDと到着・出発の経過秒が等しければ `matched`、値が異なれば `changed` に加えます。`left_only` は変更前だけ、`right_only` は変更後だけにあるキーです。時刻の欠落と0秒は区別します。

標準出力の JSON 一行は両方の読み取りと検査が成功した後に出し、差があっても集計に成功すれば終了値0を返します。入力の書き換えや中間ファイルの作成は行いません。各入力の容量は1 GiB、一行の容量は1 MiBです。`-` は片方の入力だけに使えます。

ヘッダーの欠落、不正な項目、同じキーの重複、キーの逆順は終了値65です。内容の診断には `side` と `record` が含まれます。 一組の行を比較して不正が分かった時点で、次の行を読まずに診断を返します。入出力や読取上限の診断は共通の終了値と形式を使います。比較はこの二つの表の識別子と対象の値を扱います。便IDが振り直された場合は、変更前後の別のキーとして数えます。

順不同の入力は、検査済みの射影と外部ソートを組み合わせて比較できます。 [利用手順と作業領域](../../docs/studies/UNSORTED_STOP_TIME_DIFF.md)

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
