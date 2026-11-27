# Parquet の列順と、検索に使える境界値

Parquet の統計は列の最小値・最大値を持つ。どの比較順で集計したかも、検索で使う条件になる。特に INT96 の時刻は、保存済みの12バイトをそのまま比較した場合と、日とナノ秒を時刻順に比較した場合とで順序が変わる。新しい `INT96_TIMESTAMP_ORDER` を認識できる読者は時刻順の境界を使える。旧式の `TYPE_ORDER` と未知の列順で保存された INT96 の境界は、検索からデータを除外するためには使えない。 [列順の仕様](https://github.com/apache/parquet-format/blob/master/src/main/thrift/parquet.thrift)・[INT96 の時刻順を追加した変更](https://github.com/apache/parquet-format/pull/584)

## 配布版の読み取りを比較する

Apache の上流試験データを使い、Arrow C++ 24.0.0・26.0.1、arrow-rs の `parquet` 59.0.0・60.2.0 を比較した。C++ は公式の PyArrow wheel に含まれるヘッダーと共有ライブラリに直接リンクした。Rust はクレートの公開版を使い、入力に必要な Snappy を有効にした。各読者で統計を読み、別の実行で列の値を全件取得した。選別規則が走査を許した場合だけ、同じ読者のデータ読取り API を再実行した。 [Arrow の配布方法](https://arrow.apache.org/install/)・[arrow-rs 60.2.0](https://github.com/apache/arrow-rs/releases/tag/60.2.0)・[上流の試験ファイル](https://github.com/apache/parquet-testing/blob/master/data/README.md)

上流の INT96 ファイルにある4件の時刻は、全読者で同じ順序に復元できた。4件を個別に探す検索と、範囲外の2件を探す検索を用意した。

| 読者 | 公開 API が返した列順 | 行グループ境界 | ページ境界 | 検索6件に対する走査 |
| --- | --- | --- | --- | ---: |
| Arrow C++ 24.0.0 | `UNDEFINED` | 値なし | あり | 6 |
| Arrow C++ 26.0.1 | `UNKNOWN` | 値なし | あり | 6 |
| arrow-rs 59.0.0 | `UNKNOWN` | あり | あり | 6 |
| arrow-rs 60.2.0 | `INT96_TIMESTAMP_ORDER` | あり | あり | 4 |

すべての読者で、対応する列順だけを使う選別は全件走査と同じ結果を返した。60.2.0 は範囲外の2検索で実データの読み取りを省いた。全読者が返したページ境界を生のバイト列順で使うと、一致する4件をすべて取りこぼした。 この比較順では上下限が逆転する。次の試験では、上下限が時刻順で整合する境界も調べた。上流ファイルの値と入力順は、公開された期待と照合した。 [試験ファイルの値と境界](https://github.com/apache/parquet-testing/blob/master/data/int96_timestamp_order.md)・[各版の計測値](../measurements/parquet-order.json)

## 型と値が読めても、検索条件に使えない場合

追加の INT96 入力は、上流ファイルの列順を旧来の `TYPE_ORDER` に差し替え、行グループとページにある下限を遅い時刻へ移した。データ本体の4件は変えていない。この下限は時刻順で上限以下に見える。範囲の整合性だけを見て境界を使うと、全方式で最も早い時刻を1件取りこぼした。列順に従って全体を読む場合は4件すべてを取得した。C++ 26.0.1 はこの入力の行グループ境界を公開 API から返さず、ページ境界は返した。Rust 60.2.0 は列順を伴う行グループ境界とページ境界を返した。読者が値を公開することと、その値を選別に使えることは別に確認する必要がある。

上流の `nan_in_stats.parquet` は、古い C++ 実装が作った行グループに下限 `1.0`、上限 `NaN` を持つ。全読者が二つの境界を返した。両方を無条件に比較すると `1.0` の検索が取りこぼされる。有限の下限だけを使えば `0.5` の検索で走査を省け、`NaN` の検索では行を走査して該当値を得られる。4検索に対する走査は3回で、全件走査と結果が一致した。 [上流が定めた NaN の扱い](https://github.com/apache/parquet-testing/blob/master/data/README.md#nan-in-stats)

## 検索結果を守りながら、少ない読み取りで発行する

上流の Parquet を実際に読むライブラリを、公開済みの arrow-rs 59.0.0 と 60.2.0 から静的リンクした。各依存版で、全件走査、列順と境界を確認して読み飛ばす方式、境界を無条件に使う方式の三候補を比較した。基準には前節の Arrow C++ による全件走査の16検索を使い、一致件数の列を一つの Git 承認ファイルに保存した。観測器は候補の公開関数を呼び、一致件数と実データの読取り回数を集計する。結果の照合と候補の選択は Kernel が行う。

| 発行 | 依存版 | 全件走査 | 承認した結果を保って選ばれた候補 | 無条件に境界を使う候補 |
| --- | --- | ---: | ---: | --- |
| 初回 | 59.0.0 | 16回 | 15回 | 1回、結果違反で除外 |
| 更新 | 60.2.0 | 16回 | 13回 | 1回、結果違反で除外 |
| 切り戻し | 59.0.0 | 16回 | 15回 | 1回、結果違反で除外 |

各発行では一回の要求で三候補を検証し、正式に発行されたバイナリのハッシュと、検査したハッシュが一致した。完全な観測から違反を確認した候補を除外できるようにした。観測の欠落や形式不良の候補が一つでもあれば選択を中止し、正式版を保持する。 [発行の実測](../measurements/parquet-pruning-release.json)・[候補選択の規則](../PROTOCOL.md#一回の要求で選択して発行する)

Rust・C++ の対照は同じアーカイブ、観測器、Git の承認結果を共有し、独立した発行スクリプトで同じ候補を選んだ。測ったのは固定入力での読取り回数。実規模での実行時間と、既存の CI を含めた総開発費は別途評価する。

## 再現

macOS arm64、Python 3.11 以降、Clang、Rust で実測した。[Apache の試験データ](https://github.com/apache/parquet-testing/tree/master/data)の `int96_timestamp_order.parquet` と `nan_in_stats.parquet` を同じディレクトリへ置く。スクリプトは両ファイルの SHA-256 を照合し、派生入力と実行ファイルを一時ディレクトリに作る。

```sh
python3 -m pip install --only-binary=:all: --no-deps --target /path/to/wheels/cpp-24.0.0 pyarrow==24.0.0
python3 -m pip install --only-binary=:all: --no-deps --target /path/to/wheels/cpp-26.0.1 pyarrow==26.0.1
python3 -m benchmarks.compatibility.parquet_order /path/to/fixtures /path/to/wheels
```

Rust の両版と依存は一つのロックファイルに固定した。静的リンク用の Rust アーカイブは、時刻帯照会の未使用コードを取り除くためにリンク時最適化を有効にした。すべて取得済みの場合は `--offline` を使える。
