# gtfs-stop-names
<!-- authority: agent -->

`stops.txt` から停留所名を取得し、停車時刻のCSVに `stop_name` 列を追加します。停車時刻に元からある列の並び、各行の順序、元の引用と改行を保持します。停車時刻を路線で選んでから、名前付きのCSVを作れます。

```sh
set -o pipefail
gtfs-route-count --emit csv trips.txt stop_times.txt Red |
  gtfs-stop-names stops.txt - -
```

二番目の引数はファイル名、または標準入力の `-` を受け付けます。
三番目の引数に宛先のパスを渡すと、全行の検査に成功した後で宛先を置き換えます。入力と同じパスを指定した場合も、成功時はそのパスを置き換えます。入力を保持する場合は別の宛先を指定します。`-` は標準出力を選びます。前段の終了値も発行条件に含める場合は、前段が出したCSVを確認してからそのファイルを二番目の引数に渡します。

```sh
gtfs-stop-names stops.txt selected.csv departures.csv
```

停車時刻の行に `stop_id` がある形式に対応します。名前表の列順・行順は任意です。ヘッダーから `stop_id` と `stop_name` を選び、名前表のIDの重複を拒否します。両入力のUTF-8、CSVの文法、列数、行の終端を検査します。GTFSに従い、欄内のタブと改行を拒否します。 [名前と停車時刻の定義](https://gtfs.org/documentation/schedule/reference/#stopstxt)

- 停車時刻表のヘッダーに `stop_name` があるときは拒否します。参照した停留所がない場合は `unknown_stop_id`、登録済みで名前が空の場合は `empty_stop_name` を返します。
- 診断の `table` は `stops` または `stop_times`、`record` はヘッダーから1始まりの行番号です。容量や入出力など特定の行に対応しないものは `null` です。終了値は入力形式・容量の失敗が65、確保失敗が66、入出力の失敗が74です。
- 入力と出力はそれぞれ最大1 GiB、物理行は1 MiB。索引は最大65,536件、キー本体が合計2 MiB、名前本体が合計4 MiBです。出力は全行の検査が通るまで一時ファイルに保持します。入力検査に失敗したときは既存の宛先を保持し、標準出力には何も送りません。

## ビルド

開発版の処理系をビルドし、リポジトリのルートから次を実行します。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/stdlib/text.spg.json" \
   "$repo/apps/gtfs-stop-names/stop-names.component.json" "$work/"
(
  cd "$work"
  "$repo/target/release/mizume" call stop-names.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"stop-names.component.json"}],"output":"gtfs-stop-names","receipt":"summary"}'
)
```

発行時に、引用符を含む名前、ヘッダーだけの出力、重複、未登録の停留所、標準入力、失敗時の宛先保持を照合します。[構造と発行条件](stop-names.component.json)
