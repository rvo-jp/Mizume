# GTFS の運行日例外を取込前に検査する

Research B の最初の取込工程に、`gtfs-via-duckdb` v5.0.2 の `calendar_dates` を選んだ。既存の手順で扱う VBB の公開フィードを使い、生成した CLI と実際の取込側に同じ入力を渡す。利用側が期待する列の識別、値の表現、行をまたぐ制約を切り分け、検査側と取込側の責務を決める。 [上流の取込処理](https://github.com/public-transport/gtfs-via-duckdb/blob/74c1e819492bf115dd0d9e7d5fc50902be633dce/lib/calendar_dates.js)・[上流が利用するフィード](https://vbb-gtfs.jannisr.de/2025-05-21/)

## 取込側との差

基準版 `89ba592b` の `delimited-check` は引用、UTF-8、先頭行を基準とする列数を検査する。VBBの原本と列を並べ替えた入力では、取込側とそろって74,885件を受理した。列名の欠落・重複、空のID、不正な日付と例外種別では、既存CLIが成功してDuckDBが失敗した。列数が変わる入力では両方が失敗した。

`gtfs-calendar-check` は列名と各行の値を検査し、最初に見つけた不正の種類と論理レコード番号を返す。DuckDB は `(service_id, date)` の主キー、他の表との関係、データベースの確定を担当する。比較器では実際の一表の取込処理をトランザクションに包み、失敗後に表が残らないことを確認する。上流の公開CLIの全体取込と、比較器が明示的に行うロールバックは条件が異なる。 [アプリの利用条件](../../apps/gtfs-calendar-check/README.md)

## 構造表現の判断

既存の `csv_records` が引用、UTF-8、レコード境界、ヘッダー名を扱う。アプリは列名をモジュールの関数に渡し、行からコピーせずに値を借りる。借用レコードはLFを除いた元のバイト列を含む。値を取り出す前に、妥当性を確認したCRLFのCRを除く。実データで最終列の値にCRが入る誤りを見つけ、列順と終端を変える試験を加えた。

従来のバイトバッファへの定数の追加は、ファイルの畳み込みの純粋な更新式で使えない。読み取り専用バイト列のリテラルを導入し、固定した名前を読み取り専用のビューとして渡す。実行中にバッファを確保せず、既存の型検査が書き込みを拒否する。日付の検査は、各桁を8回の有限反復で確認する。アプリの出力、終了値、入力の保持と読み取りの上限はコンポーネントに保存した。 [借りたバイト列の操作](../DESIGN.md#借りたバイト列の操作)・[保存した発行条件](../../apps/gtfs-calendar-check/calendar.component.json)

GTFSが要求する日付と例外種別の字面も検査する。上流は日付の先頭8文字を取り出してから型変換し、数値の前後にある空白を受け入れる場合がある。既存の取込がそのような入力を許すことを確認した。検査の追加によって受理範囲が狭まるため、この工程では仕様どおりの形式を要求する。

## 再現

基準版の処理系、現在の開発版、Node.js 22.22.0 を用意する。上流のソースは下記のコミットで固定する。比較には `@duckdb/node-api` と `@duckdb/node-bindings` の `1.4.4-r.4` を使った。公開フィードの `calendar_dates.csv` の SHA-256 は `2dfc070e85c1ca4acc0200097f6a1ca6a34b42ba7d50e5b5e1006dd53afdad4f`。

```sh
upstream="$(mktemp -d)"
git clone https://github.com/public-transport/gtfs-via-duckdb.git "$upstream"
git -C "$upstream" checkout 74c1e819492bf115dd0d9e7d5fc50902be633dce
(cd "$upstream" && npm install --omit=dev --ignore-scripts --no-audit --no-fund)
feed="$(mktemp)"
curl -fLsS https://vbb-gtfs.jannisr.de/2025-05-21/calendar_dates.csv -o "$feed"
python3 -m benchmarks.files.gtfs_calendar \
  --baseline "$baseline_mizume" --compiler "$candidate_mizume" \
  --node "$(command -v node)" --importer "$upstream" --feed "$feed"
```

ファイルを実際に取り込む前に、アプリの手順で `calendar_dates.csv` を検査する。全体取込では、上流READMEの同じフィードの `.csv` 一式を用意する。全体の手順で作るデータベースは、新しいパスを使う。 [上流の全体取込手順](https://github.com/public-transport/gtfs-via-duckdb/blob/74c1e819492bf115dd0d9e7d5fc50902be633dce/readme.md)
