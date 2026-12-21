# gtfs-departure-window
<!-- authority: agent -->

GTFS の停車表から、指定時刻以降の出発を元の順序で選びます。下限は運行日の始まりからの秒数で、下限ちょうどの行を含めます。24時以降の時刻も同じ運行日の経過秒として扱い、出発時刻が空の行は除きます。

```sh
cargo xtask app build gtfs-departure-window /path/to/new-output
/path/to/new-output/gtfs-departure-window stop_times.txt selected.csv 28800
/path/to/new-output/gtfs-departure-window --timepoints exact stop_times.txt exact.csv 28800
```

一番目の引数に `-` を指定すると標準入力から読みます。二番目の引数に指定したファイルには元のヘッダーと選んだ行を保存し、標準出力には `{"selected":2,"omitted":2}` のようにデータ行の件数を JSON 一行で出します。

既定の `--timepoints all` は `timepoint` の値にかかわらず抽出します。`--timepoints exact` は、列がないか表全体で空欄なら全行の時刻を正確として扱います。一件でも値があれば、`1` の行だけを正確として扱います。指定時刻より前の行や出発時刻がない行の値も、表全体の判定に使います。`0` または `1` 以外の非空の値や、`timepoint` 列の重複は診断します。 [GTFS 停車表の仕様](https://gtfs.org/documentation/schedule/reference/#stop_timestxt)

入力は1 GiB、一行は1 MiB、名前付き出力は4 GiBまでです。全行を検査し、標準出力への書込みまで成功した場合に出力ファイルを置き換えます。不正な停車行は終了値65で、ヘッダーを1とするレコード番号と理由を標準エラーに出します。 [停車表の入力契約](../gtfs-stop-times/README.md)・[構造コンポーネントと保存条件](window.component.json)
