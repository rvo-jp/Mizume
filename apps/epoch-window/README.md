# epoch-window
<!-- authority: agent -->

Research B の試作。エポックからのミリ秒を一行ずつ読み、指定した半開区間 `[FIRST, UNTIL)` の行を順番どおり保存する。入力と引数は、符号付き64ビットの正準十進表記を使う。0は `0` で表し、負数には `-` を付ける。行はLFで区切る。最後の行はLFを省略できる。上限の引数も符号付き64ビットの範囲内なので、最大値を選ぶには別の区間仕様が必要になる。

```sh
epoch-window -- event-times.txt window.txt -189388800000 31536000001
```

`--` の後ろに負の境界値を渡せる。入力の構文や範囲に違反する行は終了値65、境界の不正な順序や表記は64。合格した行を書き進めた後で拒否が起きても、既存のファイルは保たれる。読み取りと出力はそれぞれ16 MiB、行の長さは20バイトが上限。

## 発行と照合

この研究枝の処理系をビルドし、同じソースツリーから発行する。

```sh
cargo build --locked
python3 tools/build_application.py epoch-window --mizume ./target/debug/mizume
```

同じSPG関数がファイルの行とコマンドラインの境界を解釈する。既存の符号なし十進変換で桁を確認し、符号ごとの上限を検査したうえで64ビットを符号付き値として扱う。符号付き比較が範囲内の行を選び、既存の行処理が確定を行う。

USGSのGeoJSONの各 `features[].properties.time` を整数として取り出し、一行ずつ十進で保存すると実入力で再現できる。C利用側との比較では同じイベントIDと時刻のJSON Linesを使う。ソルバーを指定した環境では `--prove` で全64ビットの順序と誤った符号なし比較の反例も確認できる。 [USGSの時刻フィールド](https://earthquake.usgs.gov/data/comcat/data-eventterms.php#time)・[独立した照合](../../benchmarks/native/signed_timestamp_window.py)
