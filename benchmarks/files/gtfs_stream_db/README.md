# 運行時刻の大きな表を展開ファイルなしで取り込む
<!-- authority: agent -->

Research Bの確認。生CSVの中間ファイルを置けない場合に、下流の取込先が標準入力を扱えるかを調べる。PythonのZIP読取りで選択した表を64 KiBずつ送り、DuckDBが停留所ごとの停車時刻レコード数を保存する。親プロセスが展開長、CRCと承認した展開バイトのSHA-256、DuckDBの終了とデータベースのクローズを確認した後に、完成DBを宛先へ置く。

Python 3.13とDuckDB 1.4.4を使う。アーカイブはMBTAの公開データで、二版のSHA-256をコードに固定した。アーカイブ全体からPython標準CSVで期待する集計を作り、DBの保存値を全停留所について照合する。アーカイブ全体の照合はこの追試の基準データを固定するために行う。

```sh
python3 -m venv /tmp/gtfs-duckdb
/tmp/gtfs-duckdb/bin/pip install duckdb==1.4.4
inputs="$(mktemp -d)"
for day in 20250521 20261120; do
  curl -fLsS "https://cdn.mbtace.com/archive/$day.zip" -o "$inputs/$day.zip"
done
/tmp/gtfs-duckdb/bin/python benchmarks/files/gtfs_stream_db/replay.py "$inputs"
```

64 MiBはDuckDB側に課したOSの一ファイル上限。129,803,075バイトと109,360,123バイトの入力を受けて、公開した各DBは536,576バイトになった。ハッシュの不一致では取込側が成功しても公開せず、末尾近くで読取りが失敗するCRC不一致でも旧DBの内容とinodeを保つ。発行領域は同一ファイルシステムに置き、この工程が単独で書き込む。表全体のGTFS意味検査やZIP形式の完全な検証はこの確認の範囲外。 [データの来歴](https://github.com/mbta/gtfs-documentation/blob/master/reference/gtfs-archive.md)・[DuckDBのCSV入力](https://duckdb.org/docs/data/csv/overview)
