# gtfs-route-count
<!-- authority: agent -->

二つのGTFS表を読み、`stop_times.txt` にある全便参照を確認します。そのうち指定した路線に属する停車時刻レコードの件数を集計します。

```sh
gtfs-route-count trips.txt stop_times.txt Red
```

成功時は `{"matched":69426,"rows":2760648}` のようなJSONを一行書き、終了値0を返します。`matched` は指定路線に属する件数、`rows` は二番目の入力にあるデータ行の総数です。路線が見つからない場合も、全参照を確認できれば `matched` は0です。

- 一番目の表の `trip_id` と `route_id`、二番目の表の `trip_id` をヘッダー名で選びます。列順とデータ行の並びは任意です。引用されたIDと引用されていない同じIDは一致します。CLIの路線IDには、CSVの外側の引用符を付けず、実際の値を渡します。
- ヘッダーと各データ行のCSVの形式、UTF-8、列数、必要な識別子を調べます。GTFSのLF・CRLFを受け付け、値に含まれるタブと改行を拒否します。両表のヘッダーだけでも集計できます。
- 最初の表が正しく読めた後で、すべての便に重複がないことを確認します。次に全停車時刻の参照を検査します。対象路線以外の便もこの検査に含めます。停車順や時刻の意味、他のGTFS表との整合性は、それぞれの表を扱う工程で確認します。 [GTFS表の定義](https://gtfs.org/documentation/schedule/reference/#stop_timestxt)

入力は各1 GiB、一行は1 MiBまでです。索引は最大262,144件、保持する便IDのバイト列は合計8 MiBまでです。両入力とも、パスで指定した通常ファイルを読みます。入力の書換えと中間ファイルの生成なしに処理します。

不正な入力では終了値65を返し、標準エラーへ `{"error":"unknown_trip_id","table":"stop_times","record":6}` のような診断を出します。ヘッダーの行番号は1です。表が空、便IDが重複、読取りの上限を超過した場合など、行に結び付かない診断の `record` は `null` です。コマンドの引数の誤りは64、確保の失敗は66、入出力の失敗は74です。集計はすべての検査が成功した後に書き出します。

## ビルド

開発版の処理系をビルドし、リポジトリのルートから実行します。保存した集計、診断、入力ファイルの保持条件を発行前に照合します。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/stdlib/text.spg.json" \
   "$repo/apps/gtfs-route-count/route-count.component.json" "$work/"
(
  cd "$work"
  "$repo/target/release/mizume" call route-count.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"route-count.component.json"}],"output":"gtfs-route-count","receipt":"summary"}'
)
```

[構造と発行条件](route-count.component.json)・[索引の指定](../../docs/PROTOCOL.md#行のキーを所有する索引を構築する)
