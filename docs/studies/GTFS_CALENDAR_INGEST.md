# GTFS の運行日例外を取込前に検査する
<!-- authority: agent -->

Research B の最初の取込工程に、`gtfs-via-duckdb` v5.0.2 の `calendar_dates` を選んだ。既存の手順で扱う VBB の公開フィードを使い、生成した CLI と実際の取込側に同じ入力を渡す。利用側が期待する列の識別、値の表現、行をまたぐ制約を切り分け、検査側と取込側の責務を決める。 [上流の取込処理](https://github.com/public-transport/gtfs-via-duckdb/blob/74c1e819492bf115dd0d9e7d5fc50902be633dce/lib/calendar_dates.js)・[上流が利用するフィード](https://vbb-gtfs.jannisr.de/2025-05-21/)

## 取込側との差

基準版 `89ba592b` の `delimited-check` は引用、UTF-8、先頭行を基準とする列数を検査する。VBBの原本と列を並べ替えた入力では、取込側とそろって74,885件を受理した。列名の欠落・重複、空のID、不正な日付と例外種別では、既存CLIが成功してDuckDBが失敗した。列数が変わる入力では両方が失敗した。

`gtfs-calendar-check` は列名と各行の値を検査し、最初に見つけた不正の種類と論理レコード番号を返す。DuckDB は `(service_id, date)` の主キー、他の表との関係、データベースの確定を担当する。比較器では実際の一表の取込処理をトランザクションに包み、失敗後に表が残らないことを確認する。上流の公開CLIの全体取込と、比較器が明示的に行うロールバックは条件が異なる。 [アプリの利用条件](../../apps/gtfs-calendar-check/README.md)

## 構造表現の判断

既存の `csv_records` が引用、UTF-8、レコード境界、ヘッダー名を扱う。アプリは列名をモジュールの関数に渡し、行からコピーせずに値を借りる。借用レコードはLFを除いた元のバイト列を含む。値を取り出す前に、妥当性を確認したCRLFのCRを除く。実データで最終列の値にCRが入る誤りを見つけ、列順と終端を変える試験を加えた。

従来のバイトバッファへの定数の追加は、ファイルの畳み込みの純粋な更新式で使えない。読み取り専用バイト列のリテラルを導入し、固定した名前を読み取り専用のビューとして渡す。実行中にバッファを確保せず、既存の型検査が書き込みを拒否する。日付の検査は8桁の入力を照合し、標準の暦モジュールを使って西暦の日付に変換する。アプリの出力、終了値、入力の保持と読み取りの上限はコンポーネントに保存した。 [借りたバイト列の操作](../DESIGN.md#借りたバイト列の操作)・[保存した発行条件](../../apps/gtfs-calendar-check/calendar.component.json)

GTFSが要求する日付と例外種別の字面も検査する。上流は日付の先頭8文字を取り出してから型変換し、数値の前後にある空白を受け入れる場合がある。既存の取込がそのような入力を許すことを確認した。検査の追加によって受理範囲が狭まるため、この工程では仕様どおりの形式を要求する。

## 実際の取込と資源使用量

候補 `b41f27be` と基準版を別にビルドした。macOS arm64と、新しく用意したDebian 13のaarch64仮想環境で、2件の正常入力と10件の変異を照合した。上流が失敗した8件のうち7件を、候補はデータベースの処理前に拒否した。重複キーの1件は主キーで検出した。日付の接尾辞と例外種別の前後空白は、GTFSの表現に従って候補が拒否し、上流の変換は受理した。両環境で17件の保存条件を検証して候補を発行し、発行したSPGのSHA-256が一致した。 [アプリの発行記録](../measurements/gtfs/calendar-dates-ingest/component-delivery.json)

公開原本1,245,392バイトを使った11回の中央値を示す。起動から終了までを測定し、順番を交替した。Linuxでは Python の子プロセスに継承された実行前のRSSを除くため、GNU timeが起動したプロセスのRSSを用いた。

| 環境 | 汎用CSV検査 | カレンダー検査 | 独立した一表の取込 |
| --- | ---: | ---: | ---: |
| macOS arm64 | 11.59 ms・1.45 MiB | 14.85 ms・1.47 MiB | 153.35 ms・87.55 MiB |
| Debian aarch64 | 9.34 ms・1.04 MiB | 10.81 ms・1.10 MiB | 157.80 ms・120.48 MiB |

カレンダー検査にかかる時間は一表の取込時間の約7〜10%だった。二つの処理は別々に起動して測っている。稼働中のサービスや別のフィードでの性能は引き続き作業量に応じて測る。 [macOSの測定](../measurements/gtfs/calendar-dates-ingest/macos-arm64.json)・[Debianの測定](../measurements/gtfs/calendar-dates-ingest/linux-aarch64.json)

macOSでは検査後に公開CLI `gtfs-to-duckdb` でVBBフィードの12ファイルをまとめて取り込み、データベースを再度開いて運行日例外74,885件と停車時刻5,713,637件を確認した。不正な日付では検査を追加すると取込を開始せず、新しいデータベースが作られなかった。取込だけでは同じ入力で失敗し、途中のデータベースが作られた。重複キーでは検査を通った後に取込が失敗したため、作業用データベースを利用側に渡さず、先に成功したデータベースのハッシュを保持した。 [全体取込と失敗時の記録](../measurements/gtfs/calendar-dates-ingest/full-pipeline-macos.json)

## 再現

基準版の処理系、現在の開発版、Node.js 22.22.0 を用意する。Linuxの測定にはGNU timeも使う。上流のソースは下記のコミットで固定する。比較には `@duckdb/node-api` と `@duckdb/node-bindings` の `1.4.4-r.4` を使った。公開フィードの `calendar_dates.csv` の SHA-256 は `2dfc070e85c1ca4acc0200097f6a1ca6a34b42ba7d50e5b5e1006dd53afdad4f`。

```sh
upstream="$(mktemp -d)"
git clone https://github.com/public-transport/gtfs-via-duckdb.git "$upstream"
git -C "$upstream" checkout 74c1e819492bf115dd0d9e7d5fc50902be633dce
(cd "$upstream" && npm install --omit=dev --ignore-scripts --no-audit --no-fund --no-save \
  @duckdb/node-api@1.4.4-r.4 @duckdb/node-bindings@1.4.4-r.4)
feed="$(mktemp)"
curl -fLsS https://vbb-gtfs.jannisr.de/2025-05-21/calendar_dates.csv -o "$feed"
python3 -m benchmarks.files.gtfs_calendar \
  --baseline "$baseline_mizume" --compiler "$candidate_mizume" \
  --node "$(command -v node)" --importer "$upstream" --feed "$feed" --trials 11
```

ファイルを実際に取り込む前に、アプリの手順で `calendar_dates.csv` を検査する。全体取込では、上流READMEの同じフィードの `.csv` 一式を用意する。全体の手順で作るデータベースは新しいパスを使う。取込側はDuckDBの `icu` と `spatial` を読み込むため、初回の実行環境では対応する拡張を取得できる状態にする。 [上流の全体取込手順](https://github.com/public-transport/gtfs-via-duckdb/blob/74c1e819492bf115dd0d9e7d5fc50902be633dce/readme.md)

## 検査したバイト列を渡す

同じ入力パスを検査と取込で二度開くと、その間に内容が変わる場合がある。`--emit csv` では、読みながら検査した元のバイト列を一時ファイルにため、最後まで通ったときだけ標準出力へ送る。CLIの件数報告とCSV出力は同じ検査関数を呼ぶ。SPGでは `fold_file` の宛先に標準出力を指定し、出力パスの引数を必要としない。取込側には、新しく作った作業用ファイルを成功後に渡す。 [CLIの利用手順](../../apps/gtfs-calendar-check/README.md)・[SPGの出力規則](../PROTOCOL.md#読み取りと同時に出力する)

macOSとDebianの両方で発行時の保存条件20件を通過し、後半に不正がある600 KiB近い入力でも標準出力が空のままだった。実際のVBBデータを標準入力から渡し、出力が原本と同じバイト列であることを照合してから、公開CLIでフィード全体を再び取り込んだ。その後データベースを開き、運行日例外74,885件を確認した。

対照は、ファイル入力では `cp`、標準入力では `tee` で作った一時ファイルを使う。検査が成功したときにだけ `cat` で送る。どちらの方式でも出力のハッシュを照合した。公開原本の試行では単独プロセスの方が短かった。原本から同じデータ行を繰り返した約33 MiBの入力では、ファイル入力で二回の測定の順位が逆転した。この範囲で得た利点は、実行環境をまたいで検査と引き渡しを一つのCLIに任せられることにある。 [発行と試行の記録](../measurements/gtfs/verified-stream/macos-arm64.json)

```sh
python3 -m benchmarks.files.gtfs_calendar.verified_stream \
  "$feed" "$baseline_calendar_check" "$candidate_calendar_check" --trials 13
```

下流がパイプを閉じた場合、従来の生成物はOSのシグナルで終了し、入出力の診断を返せなかった。出力を行う実行入口で書き込み失敗を扱い、`csv` と `standard` の両モードで終了値74と `io_failed` を得た。不正な入力では、閉じたパイプがあっても先に入力の診断を返す。macOSとDebianでそれぞれ確認した。出力を行い得る14本の実行入口に対応を含め、残る6本は修正前と同じSHA-256になった。 [再現試験](../../benchmarks/files/test_gtfs_calendar_check.py)・[ファイル出力の規則](../PROTOCOL.md#読み取りと同時に出力する)

## 同じ検査を行うRust実装との比較

この試行の対照は、既存のCSV範囲走査、`memchr`、一時ファイルを使うRust版 `e81d7981`。当時のMizumeの保存条件20件と、取込側と照合する12件で終了値、出力、入力の保持を確認した。公開フィードの原本と、同じデータ行を28回分並べた約33 MiBの入力で、実行順を交替して中央値を測った。繰り返し入力は行単位の検査を測るために使い、主キーを持つ表への取込には使わない。 [Rustの対照実装](../../benchmarks/files/projection_rust/src/bin/gtfs-calendar-rust.rs)

| 実行環境・入力 | `c4f70f36` | 列境界を再利用する `2986014e` | Rust |
| --- | ---: | ---: | ---: |
| macOS arm64・VBB原本 | 14.07 ms | 8.98 ms | 6.68 ms |
| macOS arm64・33 MiB | 311.78 ms | 165.82 ms | 100.38 ms |
| Debian aarch64・VBB原本 | 15.14 ms | 9.71 ms | 8.30 ms |
| Debian aarch64・33 MiB | 461.13 ms | 246.47 ms | 175.40 ms |

従来の処理はCSVの文法を検査した後、必要な3列を取り出すたびに再走査していた。macOSのサンプルでは、境界を調べる関数が834件中654件でスタックの先頭にあった。列の取得を、検査済みレコードにある二つの区切りを一度求めて使う方式に変更した。33 MiBの測定は両環境で約47%短くなり、Rust版にはmacOSで1.65倍、Debianで1.40倍の差が残った。旧20例と読み取り条件も引き継いだ。 [macOSの試行](../measurements/gtfs/calendar-runtime/macos-arm64.json)・[Debianの試行](../measurements/gtfs/calendar-runtime/linux-aarch64.json)・[旧版条件の引き継ぎ](../measurements/gtfs/component-history/delimiter-offsets.json)

引用のない行だけを境界検査で特別扱いする試作 `b7cd7245` は、同じ試行の列境界再利用版から約2%の改善だったため採用しなかった。Clangの最適化を `-O3` に上げても主要な差は縮まらなかった。旧版に完全LTOを加えた別試行では33 MiBが312 msから273 msになった。両方の処理系で同じ製品を保守する費用は別に測る。 [LTOの試行](../measurements/gtfs/calendar-runtime/macos-lto.json)

```sh
cargo build --release --locked --manifest-path benchmarks/files/projection_rust/Cargo.toml --bin gtfs-calendar-rust
python3 -m benchmarks.files.gtfs_calendar.runtime --feed "$feed" \
  --variant before "$baseline_calendar_check" \
  --variant after "$candidate_calendar_check" \
  --variant rust benchmarks/files/projection_rust/target/release/gtfs-calendar-rust --trials 9
```

## 追加列を含むフィードを取り込む

MBTAの公開アーカイブ `20250521.zip` では運行日例外に `holiday_name` が加わる。固定したDuckDBの取込処理は追加列を理由に元のファイルを拒否し、ロールバック後に表は残らなかった。`--emit standard` は必須3列を名前で選んで標準順に出し、捨てる列も含めて入力全体の文法、文字コード、列数を検査する。独立したCSVパーサーで出力の全行の値を照合し、上流の取込処理で運行日例外73件を確認した。対象は `calendar_dates` の一表。モード選択には既存の閉じた選択型を使い、名前付きのCLI引数が型の宣言にある値を直接選ぶ。従来の件数報告と元バイト出力は引き続き3列を要求する。 [MBTAの公開アーカイブ](https://github.com/mbta/gtfs-documentation/blob/master/reference/gtfs-archive.md)・[CLIの利用条件](../../apps/gtfs-calendar-check/README.md)

差分をそろえたRust実装も同じMBTAデータを受理し、出力はMizume版とバイト単位で一致した。macOS arm64とDebian aarch64の双方で、両実装が26件の発行条件を満たし、VBBから作った12件の終了値・診断・出力も一致した。両環境でMizumeの20コンポーネントを発行し、計292件のネイティブの例を照合した。 [両環境の記録](../measurements/gtfs/extension-projection/results.json)

元のCSVと列を選んだCSVの出力を一つの畳み込みで切り替える試作では、アプリを857から830ノードに減らせた。旧モードとMBTAの出力、他19アプリの発行結果も一致した。性能差が小さく、ファイル出力に新しい条件式を追加する費用があるため、採用を見送った。 [出力処理の共有](../measurements/gtfs/extension-projection/output-sharing.json)

アーカイブから `calendar_dates.txt` を取り出し、[上流の固定手順](#再現) と同じバージョンの取込側を使って比較する。

```sh
python3 -m benchmarks.files.gtfs_calendar.extension_projection \
  --app "$candidate_calendar_check" --importer "$upstream" \
  --node "$(command -v node)" --feed "$mbta_calendar_dates"
```

## 複数の表から取込用の列を選ぶ

MBTAの全体取込を試すと、`calendar_dates` を直した後に `routes` の `route_fare_class` で止まった。固定した取込側が扱わない列を表ごとに指定し、CSVの文法と列数を検査しながら指定範囲を書き出す `csv-select` を試作した。9ファイルの出力を独立したCSVパーサーで照合した。停車時刻の末尾に不正な行を加えた対照では、レコード2,760,650を診断し、既存の出力をバイト単位で保持した。

列の選択後も、上流版の `trips` が先頭の標本から引用符なしと判断し、後半の引用内コンマで失敗した。取込側の試験用コピーで同表の区切り・引用・エスケープを固定した。さらに、別途承認するデータ変換の例として `feed_info` の言語コード `EN` を `en` に整えた。上流CLIが扱う表を読み込む設定で取込が完了し、保存したデータベースを再び開いて運行日例外73件、経路385件、便105,498件、停留所10,323件、停車時刻2,760,648件を照合した。macOS arm64とDebian aarch64で同じ結果を得た。二つの互換化処置は比較の手順に明示した。 [実際の取込結果](../measurements/gtfs/feed-projection/pipeline.json)・[DuckDBのCSV形式の判定](https://duckdb.org/docs/1.5/data/csv/auto_detection)

### 動的な出力範囲と実行時間

試作では、行の出力に、読み取り専用の範囲を繰り返し並べる操作を加えた。更新後の状態から整数の要素数を決め、指定した上限を実行時に確認する。文法検査とヘッダー名の照合は既存の `csv_records` を使う。選んだ列が一つで空の場合は引用した空値を出力し、空行と区別する。指定した範囲は元の引用を保つ。範囲を得る式に索引を渡す際のスコープと、上限を超えた場合に途中まで組み立てた出力を捨てる動作も試験した。

列ごとに境界を取り直す方式を対照に、同じ行で隣り合う列を一つの範囲にまとめた。先頭の連続範囲はレコード境界の走査時に終端を記録し、末尾が引用されていない一列なら後ろから区切りを求める。Rustの対照も一走査で範囲を保持し、隣り合う列をまとめて、出力を一時ファイル経由で確定する。測定の各回で出力のSHA-256と件数を照合した。

| 実行環境・入力 | 列ごとに再走査 | 走査結果と範囲を再利用 | Rust |
| --- | ---: | ---: | ---: |
| macOS arm64・`stop_times` | 2,978 ms | 474 ms | 419 ms |
| macOS arm64・`trips` | 156 ms | 25.4 ms | 21.8 ms |
| Debian aarch64・`stop_times` | 2,625 ms | 397 ms | 364 ms |
| Debian aarch64・`trips` | 135 ms | 19.7 ms | 17.9 ms |

表は7回の中央値。`stop_times` は129,803,075バイトで、先頭の連続した9列を選ぶ。`trips` は10列を二つの範囲にまとめる。比較する順番を交替した。各実装は、引用、長いレコード、列数・選択数の上限や異常を含む64件の別入力でも比較した。 [各試行と固定した版](../measurements/gtfs/feed-projection/runtime.json)

### 採用判断と再現

実際の二つの選択で、Rustからの時間差は約9〜17%まで縮まった。停車時刻の同じ9列を逆順にする対照では範囲をまとめられず、約6倍の差が残った。レコードごとに境界を一度索引化すると、逆順の中央値が同一試行内でmacOSは6.14秒から1.63秒、Debianは3.67秒から0.94秒になった。Rustには両環境で約1.9倍の差が残った。索引の比較では同じホストで別の検証も走っていたため、同一試行内の比を使う。現行の状態に任意の位置の範囲を直接格納する型がないため、試作は16位置を固定のフィールドに展開して整数に詰めた。コンポーネントは807ノードから1,932ノードに増えた。汎用の列選択とその出力形式は研究ブランチに残す。 [索引化の比較](../measurements/gtfs/feed-projection/runtime.json)

任意順序が必要な用途で再開する場合の候補は、境界の走査で求めた範囲を上限付きの値列に保持し、その行を借りている間だけ読み取りビューに変換する方式。行の識別と寿命を借用に結び付け、別の行へ古い範囲を適用する編集を拒否できるか確かめる。対照は固定数の範囲を展開する現在の試作と、既存のCSVライブラリで索引を得る方式。型の追加費用に見合うか、任意順序の実行時間、検証する条件の数、既存のアプリへの影響で判定する。

`research/coalesced-csv-projection` の `2ef9c9a7` で処理系をビルドし、`apps/csv-select/select.component.json` を通常どおり展開して発行する。下記の `mbta_archive` は固定した `20250521.zip`。取込側、Node.js、DuckDBの版は[上流の固定手順](#再現)に従う。スクリプトが一時環境で上流CLIを実行し、互換化の各段階と結果を記録する。

```sh
python3 -m benchmarks.files.gtfs_calendar.mbta_pipeline \
  --app "$csv_select" --archive "$mbta_archive" --importer "$upstream" \
  --node "$(command -v node)"
```

実行時間は同ブランチの `benchmarks.files.gtfs_calendar.selected_columns` で比較する。`--app LABEL CLI` を方式ごとに指定し、`--stop-times`、`--trips`、`--reordered-stop-times` にはアーカイブから取り出した各ファイルを渡す。索引を使う試作は `research/indexed-csv-projection` の `dd1137e7` に固定した。

## 検査用の実行ファイルをまとめて発行する

[公開手順](#公開ソースから発行と更新を再現する)で、運行日例外、経路などの比較、USD運賃、停車時刻を検査する四つのCLIを発行する。全CLIを検証し、発行した実行ファイルのSHA-256を記録してから、新しい出力ディレクトリに置く。

`--kit` は実行ファイルをハッシュで照合する。運行日例外はネイティブCLIで検査して取込用のCSVを生成し、運賃・停車時刻もネイティブCLIで変換する。運行日例外・経路・運行日を比較する際の原本側の値は、元のCSVから独立に生成する。個別に指定するときは `--verifier` と適用する検査のオプションを使える。入力は承認済みのファイル構成とUSD運賃を前提とする。 [引き継ぐ検査](#選んだ検査を後続の更新に引き継ぐ)

macOS arm64とDebian aarch64で、同じ発行手順から固定版と2026年11月20日版を順に配置した。両環境でそれぞれ3,204,395件と2,716,363件が一致した。発行後に停車時刻の実行ファイルを1バイト変更した対照では更新を拒否し、公開先に置いたデータベースのSHA-256が一致した。 [実行ファイルとデータベースの記録](../measurements/gtfs/toolkit/results.json)

## 取込結果の値と経路の点順を照合する

固定した公開CLIとMBTAアーカイブで、同じ行数でも値や経路の順序が異なる場合を調べた。これまでのMizumeの経路は、9表の対象外の列を除き、取込側の試験用コピーに `trips` の引用規則を指定し、`feed_info.feed_lang` の `EN` を `en` にする。対照はPythonの標準CSVライブラリで同じ列を選び、`trips` の全フィールドを引用し、同じ言語コードの補正を行う。対照は変更していない取込CLIで完了した。取込CLIのオプションだけで原本を渡した場合は、`calendar_dates` の追加列で失敗した。 [公開CLIの列の取り込み方](https://github.com/public-transport/gtfs-via-duckdb/blob/74c1e819492bf115dd0d9e7d5fc50902be633dce/lib/trips.js)

17の保存テーブルについて、列名と型および重複も含む行の値を、両方向の `EXCEPT ALL` で照合した。記録した試行でMizume経路と対照は同じ値を返した。公開原本に末尾の不正行と重複キーを別々に加えると、対照では前処理と取込のそれぞれで失敗し、前回確定したデータベースのSHA-256を保持した。ただし、非引用フィールドの途中に引用符がある入力を、Pythonの `strict=True` は文字として読み、引用済みの値へ書き直す。Mizumeは2レコード目を `quote_in_unquoted_field` で拒否した。取込に必要な値の保持と、入力の字句上の妥当性には別の条件がある。 [比較と失敗時の記録](../measurements/gtfs/ingest-contract/results.json)

両方の経路が終了値0を返しても、原本の順序と照合すると、記録した試行では1,301経路中1経路の点順が違った。同じ対照を別に実行した確認では2経路が違い、少なくともこの2経路は点の集合を保持しながら並びを変えていた。取込実装は集約の前に行を並べており、DuckDBは `GROUP BY` の集約へ渡す順序を保証しない。試験用コピーで `array_agg` の中に `ORDER BY shape_pt_sequence` を加えると、全1,301経路が原本から求めた順序と一致し、ほかの保存テーブルの値も一致した。 [GTFSの点順の定義](https://gtfs.org/documentation/schedule/reference/#shapestxt)・[取込側の集約](https://github.com/public-transport/gtfs-via-duckdb/blob/74c1e819492bf115dd0d9e7d5fc50902be633dce/lib/shapes.js)・[DuckDBの順序保証](https://duckdb.org/docs/current/sql/dialect/order_preservation)

この工程の受け入れ条件は、合意した対象列の値、経路の点順、失敗時の前回確定版の保持。除外する列や表を明示し、引用形式の変更と承認した言語コードの補正を区別する。主キーと表間参照の検査は取込側で行う。新しいデータベースは利用側から分離した同じファイルシステム内に作り、取込が成功し、原本と経路の点順を照合できてから利用側へ渡す。この段階の試験は閉じた成果物への置換を対象とした。実行中の書き手との競合や電源断の耐久性は別の条件とする。

実際の取込で必要な列選択は、既存ライブラリまたは現在の試作で表現できる。逆順の列選択を支える新しい型は、それを必要とする製品が見つかった段階で再評価する。この工程で優先して試すのは、終了値に加えて、独立した結果の検査を通った場合にだけ利用側へ渡す構成。

`research/gtfs-ingest-contract` の `6628fe1c` には比較コードと以前の列選択コンポーネントがある。取込側と実行環境は[固定手順](#再現)を使う。発行したMizumeの列選択CLIと、[固定したMBTAアーカイブ](https://cdn.mbtace.com/archive/20250521.zip)を指定する。

```sh
python3 -m benchmarks.files.gtfs_calendar.ingest_contract \
  --app "$csv_select" --archive "$mbta_archive" --importer "$upstream" \
  --node "$(command -v node)"
```

### 点順の照合を通ったデータベースを引き渡す

原本側はPythonの標準CSVライブラリで点を読み、経路ごとに `shape_pt_sequence` で並べる。候補側はDuckDBから経路ごとのWKBを一度ずつ読み、格納された順に点を取り出す。両側から経路ID、経路内の位置、座標のbinary64ビット列を出し、Mizumeで発行した既存の `line-compare` で照合する。ホストの試作は、取込の終了値と比較結果が良い場合に、閉じた候補データベースを同じファイルシステム内で置換する。 [照合CLIの条件](../../apps/line-compare/README.md)・[DuckDBのWKB出力](https://duckdb.org/docs/lts/core_extensions/spatial/functions#st_aswkb)

macOS arm64、macOS x86_64（Rosetta）、新規のDebian 13.7 aarch64環境で同じ結果を得た。正順の候補は全441,952点が一致して引き渡された。集約内の順序を意図的に逆にした候補は、取込CLIが終了値0を返したが440,886点が異なり、前回のデータベースを保持した。停車時刻の末尾の不正行と運行日例外の主キーの重複でも同じデータベースを保持した。比較CLIは各ターゲットで同じコンポーネントから発行し、16件の保存条件を通した。 [三環境の記録](../measurements/gtfs/shape-publication/results.json)

点をSQLで一行ずつ展開する最初の方式は、3 GiBのDebian環境でメモリ不足となった。経路単位の読取りに変え、旧方式の点列とバイト単位で一致することを別途確認した。Linuxでは `TMPDIR` に原本、加工用CSV、前回版と候補データベースを置けるディスク上のディレクトリを指定する。試験は固定MBTAデータと互換化を使い、取込CLIには点順を明示する変更を試験用コピーにだけ適用した。

`research/gtfs-ingest-contract` の `7f82102b` をチェックアウトし、同じ版で [line-compareを発行](../../apps/line-compare/README.md#ビルド)する。取込側は[固定手順](#再現)を使う。

```sh
python3 -m benchmarks.files.gtfs_calendar.shape_publication \
  --archive "$mbta_archive" --importer "$upstream" \
  --node "$(command -v node)" --verifier "$line_compare"
```

### 同じ件数の値変更を拒否して引き渡す

取込後の運行日例外を一件だけ反転させると、経路と件数の検査を通っても元データと異なる。元CSVのサービスID・日付・例外種別を、取込後の値と経路の点列に加えて照合した。緯度・経度は丸め前の十進値で範囲を検査する。例えば `90.0000000000000001` はbinary64では `90.0` に丸められるため、丸め後の範囲検査では捉えられない。 [GTFSの型と範囲](https://gtfs.org/documentation/schedule/reference/#field-types)

固定原本で441,952点と73件の例外が一致した。例外を一件だけ変えた候補、経路を逆順にした候補、末尾の不正行、主キー重複で前回版を保持した。比較コマンドが終了値0を返しても、報告した一致件数が期待した総数と違う場合は置換前に拒否する。macOS arm64とDebian aarch64で、同じ固定依存から再構築して確認した。対象は経路ID・点の順序・座標ビット列と運行日例外の値。一度実施した17テーブルの比較は、この引き渡しの検査範囲とは異なる。 [再現結果](../measurements/gtfs/reproduced-handoff/results.json)

経路と運行日例外の初期試作を確認する場合は、[公開手順](#公開ソースから発行と更新を再現する)で作業ディレクトリと固定した取込側を用意し、[line-compareを発行](../../apps/line-compare/README.md#ビルド)する。次の手順はリポジトリのルートで実行する。

```sh
mbta_archive="$research_dir/mbta-20250521.zip"
curl -fLsS https://cdn.mbtace.com/archive/20250521.zip -o "$mbta_archive"
python3 -m benchmarks.files.gtfs_calendar.shape_publication \
  --archive "$mbta_archive" --importer "$upstream" \
  --node "$(command -v node)" --verifier "$line_compare"
```

後続版を実ファイルへ出す場合は、承認済みと対象のアーカイブ、対象のSHA-256、出力先を指定する。対象ファイルとハッシュは上記の再現結果に記録した。既存データベースへの外部からの書き込みが終了してから実行する。この更新手順を同じ出力先に同時に使う場合は、確定時に [公開済み版の検査を引き継ぐ](#同じ出力先を使う更新の確定)。出力先を省略すると一時領域で検査する。

```sh
python3 -m benchmarks.files.gtfs_calendar.feed_update \
  --approved "$mbta_archive" --archive "$revision_archive" --sha256 "$revision_sha256" \
  --importer "$upstream" --node "$(command -v node)" --verifier "$line_compare" \
  --output "$research_dir/checked.duckdb"
```

2025年5月22日版で442,201点・100例外の照合を通過し、指定先にデータベースを配置した。2024年1月1日版は4ファイルのヘッダー構成変更を報告し、両環境で出力先を保持した。macOSでは対象アーカイブのSHA-256不一致でも同じ状態を確認した。

### 実際のフィード更新で変更箇所を調べる

承認済みの2025年5月21日版に対し、直後の2025年5月22日版と、2026年11月20日版を同じ取込条件で試した。32ファイルの名前と各ヘッダーはどちらも一致し、取込規則やMizumeの構造を編集せずに、順に442,201点と380,170点を照合して引き渡せた。過去版の2024年1月1日は `agency.txt` など4ファイルの構成または列が異なるため、確認すべきヘッダーを返した。この試作は承認済みのヘッダーと照合するため、異なるヘッダーのうち利用側に影響しないものも確認の対象になる。 [公開アーカイブの一覧](https://cdn.mbta.com/archive/archived_feeds.txt)・[結果と対象版](../measurements/gtfs/feed-updates/results.json)

今回の二つの更新では、Research A で移す対象として想定した列契約の編集は発生しなかった。同じ運用を既存ライブラリと独立した検査でも実行できる。次の費用比較は、利用条件やコードに変更が必要な実際の保守課題を選ぶ。

`research/gtfs-ingest-contract` の `687edad9` を使う。元のアーカイブと更新先を指定し、更新先のSHA-256を記録から渡す。

```sh
python3 -m benchmarks.files.gtfs_calendar.feed_update \
  --approved "$mbta_archive" --archive "$revision_archive" --sha256 "$revision_sha256" \
  --importer "$upstream" --node "$(command -v node)" --verifier "$line_compare"
```

## 運賃をセント単位で検査する

MBTAの2025年5月21日版と2026年11月20日版には、USDの `fare_products.txt` がそれぞれ96件と119件ある。GTFSの金額の定義は十進の通貨単位を使う。座標の確認に使った `f64` と別に、固定小数点の変換を既存の符号なし整数と直和型で定義した。成功した場合だけセント単位の値があり、桁の指定を超える小数と64ビットの範囲超過は個別の診断になる。 [GTFSの金額の意味](https://gtfs.org/documentation/schedule/reference/#field-types)・[標準モジュール](../../stdlib/README.md#fixed_decimal)

`gtfs-fare-check` は入力の既知の2列を探し、各値を整数に変換して件数と範囲を報告する。GTFSはフィールド内の改行を禁止しており、各行を独立したCSVレコードとして検査する。試作の最初の版ではレコードの完了を前提としたため、引用が次行へ続く入力を一行遅れて検出した。各行の終端で引用が閉じたことを検査することで、問題のある行を報告できた。 [GTFSのファイル要件](https://gtfs.org/documentation/schedule/reference/#file-requirements)・[CLIの仕様](../../apps/gtfs-fare-check/README.md)

macOS arm64とDebian aarch64で保存した14件の入出力を通過した。公開アーカイブの計215行・32種類の金額表記を、Pythonの十進演算で求めたセント値と照合した。CLIでも前者の範囲0〜2,200セント、後者の範囲0〜3,000セントと、それぞれの件数が一致した。元の整数変換モジュールの依存ハッシュは同じで、`line-slice` と `jsonl-sum` を変更せずに再発行できた。 [観測と入力のハッシュ](../measurements/gtfs/fixed-fare-amounts/results.json)

```sh
python3 -m benchmarks.files.gtfs_calendar.fare_amounts --binary "$mizume" \
  --archive "$mbta_archive" "$mbta_sha256" \
  --archive "$revision_archive" "$revision_sha256"
```

### 照合した運賃をDuckDBへ引き渡す

固定した取込側は運賃表を扱わない。運賃も保持する更新では、発行した `gtfs-fare-check` を `--fare-checker` で指定する。CLIが検査した入力を、DuckDBの `DECIMAL(20, 2)` から `UBIGINT` のセント値へ変換する。 `mizume_fare_products` は商品、利用者区分、媒体のIDの組をキーとし、区分と媒体の省略は空文字列で表す。名称と通貨も保存する。元のCSVから独立に求めた値を候補のテーブルと一行ずつ照合する。 [GTFSの運賃表](https://gtfs.org/documentation/schedule/reference/#fare_productstxt)

macOS arm64とDebian aarch64で、2025年5月21日版の運賃96件がすべて一致した。候補の1件を1セント変更すると、行数を保ったまま不一致となり、以前のデータベースを保持した。2026年11月20日版では経路の点380,170件、例外88件、運賃119件を照合して置換した。そのファイルを運賃の指定を省略して更新すると、運賃表の消失を拒否した。対象はUSDの運賃商品。運賃規則との結合は独立した利用条件として扱う。 [照合結果](../measurements/gtfs/fare-handoff/results.json)

```sh
python3 -m benchmarks.files.gtfs_calendar.feed_update \
  --approved "$mbta_archive" --archive "$revision_archive" --sha256 "$revision_sha256" \
  --importer "$upstream" --node "$(command -v node)" --verifier "$line_compare" \
  --fare-checker "$gtfs_fare_check" --output "$research_dir/checked.duckdb"
```


### 実便の区域と現金媒体から一レグの運賃を求める

承認したMBTA二版で、実便の日付、停車順、乗降、区域とネットワークを確認した。Mizumeの共有ライブラリに運賃規則、媒体別商品、価格文字列を別々に渡す。SPGで区域と商品・媒体を照合し、標準の固定小数点変換でセントを求める。新しい版ではFitchburg Lineの両停留所が鉄道全域にも属し、複数所属のまま該当規則を選べた。macOSとGNU/Linuxのarm64で同じSPGを発行し、保存条件10件、実便の結果4件、旧値を区別する規則変更3件がSQLiteとDecimalの対照条件に一致した。 [実便と照合値](../measurements/gtfs/one-leg-fares/results.json)・[再現手順](https://github.com/rvo-jp/Mizume/tree/fc6bd1115b524dbd058fe29f9e98bdb9e842e91b/benchmarks/files/gtfs_one_leg_fare)

Charlestown Ferryの現金は370セントから240セントへ変わり、North StationからFitchburgは両版とも1,225セントだった。規則の接続を変えると、商品表が同じまま鉄道が650セントになった。新版の船を同額の鉄道商品へ結び直すと240セントのまま商品IDだけが変わった。利用側の検査では、金額と商品・レググループを照合する。対象はこの二路線の単一レグと現金で、乗継、時間枠、優先度の評価は別の条件を要する。 [GTFSの規則](https://gtfs.org/documentation/schedule/reference/#fare_leg_rulestxt)・[MBTAの規則拡張](https://github.com/mbta/gtfs-documentation/blob/master/reference/gtfs.md#fare_leg_rulestxt)


#### 運行日と運賃を同じ索引から照会する

二版をそれぞれ一日分のSQLiteに索引化し、C++からMizumeで発行した静的ライブラリを呼んだ。それぞれ116便で、停車順・乗降・区域・規則・媒体別商品を同じDBの読取りトランザクションで確認した。索引には個々の運賃を保存しない。既知四区間のほかに、索引を作ったあとでNorth StationからWaverleyへ向かう便を選び、両版とも650セントを得た。旧版のSHAや別の運行日を指定すると接続開始時に拒否し、索引の再作成は旧ファイルを置き換えなかった。 [再現コード](https://github.com/rvo-jp/Mizume/tree/452ede774391f33569e63ddde2e5c0688c2fb7d9/benchmarks/files/gtfs_one_leg_fare#版別の索引を作りネイティブの利用側で連続照会する)

両arm64で、二版の索引は188,416バイトと204,800バイト、作成は4.1〜5.5秒。GNU/Linuxの実行追跡で照会プロセスはZIPを開かず、別の実行ファイルを起動しなかった。同じDBとC++入口を使うSQLite結合の対照も、原本から得た六件と一致した。接続を保持した往復の中央値はMizumeが25〜51 µs、SQLiteが40〜64 µs。起動を含む初回の中央値は両方式とも対象環境によって約1〜5 ms。繰り返しの全表走査を避けた効果は索引の効果であり、開発費用の比較は行っていない。 [環境、測定と成果物](../measurements/gtfs/one-leg-fares/indexed.json)


#### 別々に発行する利用側とライブラリの配置を照合する

規則、媒体別商品、結果の欄とバイト順を三つの宣言で定め、SPGの読み書き、Pythonの変換、C++のヘッダーを生成した。出発・到着区域を交換した版も、Cの引数型と格納幅は同じ。宣言から公開シンボル名を導くと、独立に作った二版を混ぜた場合にC++のリンクとPythonの検索が止まった。両arm64で、両方向の混在を拒否し、正しく組んだ二版では保持例10件と実運賃4件がそれぞれ一致した。 [実装と対照](https://github.com/rvo-jp/Mizume/tree/a9c765f0c0a4f23953f2ed862f9216c6c1e27c5a/benchmarks/files/gtfs_one_leg_fare#別発行する部品のバイト配置を固定する)・[成果物と照合値](../measurements/gtfs/one-leg-fares/wire.json)

元のMBTA規則を使った対照で配置照合を外すと、同じ商品・240セントでも別のレググループが選ばれた。識別子は欄の位置を含む宣言を照合する。規則自体の意味は原本から独立に確認する。一組のビルドとして配る場合は同じSPGに固定したヘッダーとアーカイブを使う。別々に発行する利用先で互換性が必要になったときに、宣言を共有する費用と旧版の公開名を維持する方法を再評価する。

## 停車時刻の経過秒を照合する

GTFSの停車時刻は運行日の基準点からの経過時間を表す。24時以降の値があり、基準点は運行日の現地正午から12時間を引いた時刻になる。DuckDBの `INTERVAL` は月、日、マイクロ秒を別々に保存する。 `1 day` と `24:00:00` の `epoch` は同じでも、ニューヨークで夏時間が始まる前日の正午に加えると、前者は翌日の12時、後者は13時になった。この取込では月・日の成分を許さず、到着・出発の経過秒を整数で照合する。 [GTFSの時刻の定義](https://gtfs.org/documentation/schedule/reference/#field-types)・[DuckDBの間隔の表現](https://duckdb.org/docs/lts/sql/data_types/interval)

`--stop-time-projector` に [gtfs-stop-times](../../apps/gtfs-stop-times/README.md) を指定すると、原本と候補を便ID・停車順の組で並べ、停車位置ID、到着と出発の秒、時刻の欠落を照合する。原本の並びが適合済みなら並べ直しを省く。確認するのは指定された値の保持。運行経路との結合や暦への変換は利用側で扱う。

macOS arm64とDebian aarch64で、2025年5月21日版の停車時刻2,760,648行を含む3,202,769件が一致した。両環境で、候補の到着時刻1か所を24時間から暦の1日に置き換えると、件数が同じまま候補を拒否し、前回のデータベースをバイト単位で保持した。Debianでは2026年11月20日版の停車時刻2,335,272行を含む2,715,649件を照合して更新した。停車時刻だけを抽出した初期の試行では、原本側のCSV読み取りに約9〜11秒、SQL抽出に約2〜3秒、Mizumeの行照合に0.1秒未満かかった。工程全体の性能比較には、同じ入力・受け入れ条件・負荷での測定が残る。 [入力のハッシュと両環境の結果](../measurements/gtfs/stop-time-fidelity/results.json)

[公開手順](#公開ソースから発行と更新を再現する)の環境を用意し、[gtfs-stop-timesの手順](../../apps/gtfs-stop-times/README.md#ビルド)でCLIを発行する。候補を変える対照も確認する場合は、次を実行する。実ファイルを更新する場合は、[運賃を含む更新コマンド](#照合した運賃をduckdbへ引き渡す)に同じオプションを加える。

```sh
python3 -m benchmarks.files.gtfs_calendar.shape_publication \
  --archive "$mbta_archive" --importer "$upstream" \
  --node "$(command -v node)" --verifier "$line_compare" \
  --fare-checker "$gtfs_fare_check" --stop-time-projector "$gtfs_stop_times"
```

### 原本側の変換をMizumeのCLIに移す

原本側は行を一つずつ借り、標準のCSVモジュールで確認した行から必要な列だけを取り出す。経過秒、欠落、解釈できない値を直和型で表し、行の状態レコードに保持する。出力では時刻があるときだけ十進値を出す。ファイル末尾までの検査に成功するまで宛先を置換しない。 [アプリの条件](../../apps/gtfs-stop-times/README.md)・[レコード型](../DESIGN.md#レコード型とフィールドの同一性)

初版は引用符を含むだけで、指定した各列を求めるたびに行末まで走査した。候補版は検査済みの行で必要な区切りまでを読み、エスケープされた引用符に当たる場合は標準の範囲検査に戻る。BOMはヘッダーの前だけで解釈する。後の行の識別子に含まれるU+FEFFを値として保持する。検査した12種の列配置と引用規則では、18,000行が別実装と一致した。

macOS arm64で実フィードと全フィールドを引用した対照を用意し、MizumeとRustを順序を交替しながら5回ずつ実行した。Pythonの標準CSVライブラリによる原本の変換と、両者の全出力を照合した。時間はCSV入力から照合用ファイルの置換までの中央値。DuckDBの取込は計測区間から外した。Rustの対照は `csv` 1.4.0 を使い、計測した有効な入力で同じ出力を作る。CSVの構文エラーの受け入れ規則は利用する処理系ごとに異なる。 [RustのCSVパーサーの規則](https://docs.rs/csv/1.4.0/csv/struct.Reader.html#section-error-handling)・[各試行と入力ハッシュ](../measurements/gtfs/native-stop-time-projection/results.json)

| 入力 | Mizume初版 | Mizume候補版 | 候補版と交互に測ったRust |
| --- | ---: | ---: | ---: |
| 2025年5月21日版 2,760,648行 | 0.93秒 | 0.79秒 | 0.75秒 |
| 同じデータの全列を引用 | 3.57秒 | 1.03秒 | 0.88秒 |
| 2026年11月20日版 2,335,272行 | 0.76秒 | 0.64秒 | 0.63秒 |
| 同じデータの全列を引用 | 3.00秒 | 0.86秒 | 0.73秒 |

発行したCLIと[固定したアーカイブ](#同じ件数の値変更を拒否して引き渡す)を指定して再実行できる。

```sh
export CARGO_TARGET_DIR="$research_dir/rust-target"
cargo build --release --locked --manifest-path benchmarks/files/gtfs_calendar/rust_projection/Cargo.toml
python3 -m benchmarks.files.gtfs_calendar.stop_time_projection \
  --projector "$gtfs_stop_times" --rust "$CARGO_TARGET_DIR/release/stop-times-rust-control" \
  --archive "$mbta_archive" "$mbta_sha256" \
  --archive "$revision_archive" "$revision_sha256" --quote-all
```

### 選んだ検査を後続の更新に引き継ぐ

2026年11月20日版で、停車時刻の検査を指定し忘れると、運賃・例外・経路380,377件が一致したまま、運行日の経過時間を暦の日数に置き換えたデータベースが引き渡された。

後続版は、利用者が選んだ運賃と停車時刻の検査名を `mizume_handoff_checks` に保持する。候補のデータと検査名を一緒に作り、照合した候補だけで出力先を置換する。以前の出力に記録された検査を指定し忘れた場合は、必要なオプションを示し、既存のファイルを保つ。検査名の記録に先立つ版で運賃表がある場合は、その表を保持対象として扱う。macOS arm64とDebian aarch64で停車時刻の指定を省いた更新を拒否し、以前のファイルのSHA-256が同じだった。出力先への書き込みを一つのプロセスで行う運用を前提とする。 [変更前と後の記録](../measurements/gtfs/retained-checks/results.json)

### 利用者に見える運行日を確認する

経路と停車時刻と運行日例外の元の値が一致していても、取込時に作る `service_days` に誤りがあれば、利用側の `arrivals_departures` から出発情報が消える。2026年11月20日版の候補で運行日を1行だけ移した対照では、特定の便の出発情報29件が消えたが、従来の2,715,649件の照合は通過した。

原本の週間カレンダーを開始日から終了日まで展開し、例外の追加・削除を適用した日を独立に求める。サービスIDと日付の組として、2025年5月21日版は1,626件、2026年11月20日版は714件あった。macOSとDebianで、これらを含む全3,204,395件と全2,716,363件を照合した。固定版の対照は1運行日だけをずらし、行数を保ちながら該当便の出発情報31件を消す。照合はこの1行の差を検出して候補を拒否し、以前のデータベースを保持した。 [原本仕様](https://gtfs.org/documentation/schedule/reference/#calendartxt)・[照合と利用側への影響](../measurements/gtfs/derived-service-days/results.json)

### 出発案内に必要な照合範囲を決める

2026年11月20日版のRed Lineの便 `77871021` で、停車順50の出発案内を確認した。候補の `stop_times.pickup_type` を1行だけ通常乗車から乗車不可へ変えると、その地点で乗れる出発が11件から0件になった。別の対照で `trips.service_id` を1行だけ置き換えて再取込すると、2026年11月20日に運行予定のなかった出発が表示された。いずれも従来の2,716,363件が一致した。変更は固定した公開フィードから用意した対照に加えた。 [独立した対照と対象値](../measurements/gtfs/departure-consumer/results.json)・[GTFSの乗降条件](https://gtfs.org/documentation/schedule/reference/#stop_timestxt)

候補を別々に用意し、次の問い合わせを変更前後のデータベースに実行した。乗車区分の対照には日付条件を加えず、便と運行日の対応を変えた対照では末尾の日付条件を加える。未記入の乗車区分は通常乗車を意味する。

```sql
SELECT count(*)
FROM arrivals_departures
WHERE trip_id = '77871021' AND stop_sequence = 50
  AND t_departure IS NOT NULL
  AND coalesce(pickup_type::VARCHAR, 'regular') = 'regular'
  -- AND "date"::DATE = DATE '2026-11-20'
```

照合の対象は、時刻表に従い、予約なしで乗車できる出発とした。便・運行日の対応、乗車区分、出発の絶対時刻を利用側で検査する。固定したフィードには同じ時間帯を使う事業者が2件あり、頻度運行は0件だった。 [上流の出発案内ビュー](https://github.com/public-transport/gtfs-via-duckdb/blob/74c1e819492bf115dd0d9e7d5fc50902be633dce/lib/stop_times.js#L186)

原本の `stop_times` と運行日を原本の便IDで結合し、停車位置と出発の絶対時刻を独立に生成した。2026年11月20日版の8,624,094件がmacOS arm64とDebian aarch64で出発案内と一致した。乗車区分の差で11件が消え、便と運行日の対応の差で48件が増えることを確認した。表示ビューだけで出発時刻を1分または1ミリ秒ずらした対照でも差が出た。元のテーブルの関係をすべて照合しても、ビュー固有の時刻差は捉えられない。 [正誤候補の観測](../measurements/gtfs/departure-consumer/results.json)

2025年5月21日版は33,688,019件で一致した。比較用の出力は片側1,322,928,091バイトとなり、`line-compare` の1 GiBを超えた。試作では標準ライブラリのバイト比較を使う。並行比較中に実行した、ミリ秒以下の差も検出する版では、候補の読み出しが180秒で止まった。ほかの大きな比較を終えてやり直すと、展開から全件照合まで約123秒で一致した。二つの展開結果を保持すると約2.65 GB必要なため、取込の確定条件に組み込む際は、分割した値の比較や一時ファイルを減らす方式を測る。この時点の取込手順では従来の照合を確定条件とし、出発案内は独立した検証として実行した。

### 出発案内を取込の確定条件に加える

固定した2版について、照合開始から180秒以内、比較出力ファイル0個、DuckDBの並べ替えの一時領域512 MiB以下を試行条件とした。2 GiBはDuckDBのバッファ設定で、プロセス全体のメモリとは別に記録した。正本のCSVから生成した参照と実際の出発案内ビューを逐次比較し、同じ結果を最後まで返して両方の生成処理が正常終了した場合に限って受理する。 [試行前に定めた条件](../measurements/gtfs/departure-stream/conditions.json)・[DuckDBの設定](https://duckdb.org/docs/1.4/configuration/overview)

2025年5月21日版のmacOS試行では、一度に全件を並べ替えると、二つの出力ファイルをなくしてもDuckDBの一時領域が約2.4 GiBに達した。型付きのまま並べ替える方式も、1スレッドと2スレッドの両方で512 MiBを超えた。便IDで16個の区間に分け、各区間を並べ替えて順に出力すると、33,688,019件が約65秒で一致し、DuckDBの一時領域は0だった。区間境界は並べ替え用の手掛かりとして使う。最初と最後の範囲を開いたままにして、元の便一覧の外側に出現する余計な行も含めて比較する。 [各方式の測定値](../measurements/gtfs/departure-stream/results.json)

`--departure-check` を指定すると、従来の照合に続いて出発案内も比較し、成功後にデータベースを配置する。一度選んだ検査はDBに記録し、後続の更新で省略すると置き換えを拒否する。対象は時間帯が一種類、頻度運行なし、停車時刻が便IDと停車順で整列・一意のフィードにおける予約不要の出発。対象が外れた場合、照合に失敗した場合、中断・期限切れの場合も、以前のデータベースを保持する。この手順を並行実行する場合は、[確定時の検査](#同じ出力先を使う更新の確定)を同じ更新プログラムが担う。 [処理の確定箇所](../../benchmarks/files/gtfs_calendar/shape_publication.py)

macOS arm64で2版を初回配置・更新として通した。旧版は従来の3,204,395件と出発33,688,019件、新版は従来の2,716,363件と出発8,624,094件が一致した。新版の候補だけで乗車区分、便の運行日、表示時刻を1ミリ秒変えた対照は、従来の照合を通っても出発案内で拒否された。検査の省略、比較期限切れ、進行中の比較への割り込みでも配置済みのDBのSHA-256を照合した。 [一致・拒否・中断の記録](../measurements/gtfs/departure-stream/results.json)

#### 同じ出力先を使う更新の確定

候補の照合中に別の更新が公開されると、開始時に読み取った条件だけでは、後から追加された保存検査を引き継げない。小型のDuckDBを使った対照では、弱い候補が開始時のDBを読んだ後で、停車時刻の検査を含む候補を別プロセスで公開した。弱い候補を再開すると、修正前は置き換えに成功して新しい検査を失った。

修正版は、最初の確認と確定前の確認で、出力先の親ディレクトリを短時間ロックする。候補の取込と全件照合はロックの外で進む。確定時はロックを取得してから、宛先と書込みログの状態を調べ、最新の公開済みDBの保存検査を照合し、同じロック内で置き換える。同じスケジュールで弱い候補は停車時刻の検査が不足して拒否され、先に公開したDBのSHA-256を維持した。 この結果と関連する14件の試験を、macOSとDebianのarm64で確認した。

最初の時点でDBが存在する場合と存在しない場合を回帰試験で扱う。置き換えに入った時点の競合するロック取得が失敗することも確かめる。対象は同じローカルディレクトリ内でこの手順を使う更新。親ディレクトリは更新中もその位置に保ち、外部のDuckDB書込みは終了させる。DBファイルの置き換え後にも同じロックを使えるよう、ディレクトリを対象とする。 [二つのプロセスでの観測](../measurements/gtfs/concurrent-publication/results.json)・[同期を明示した試験](../../benchmarks/files/test_gtfs_ingest_handoff.py)

### 公開ソースから発行と更新を再現する

検証した公開コミットは [`49441422`](https://github.com/rvo-jp/Mizume/tree/49441422b41d005ba328826f4e30a0712919d262)。[開発版のビルド要件](../../README.md#開発版の取得とビルド)に加え、Git、curl、Python 3.11以降、Node.js 22.22.0とnpmを用意する。Linuxにはタイムゾーンデータ（Debianでは `tzdata`）も必要。取込側のコミットとnpm依存も固定する。初回はDuckDB 1.4.4の署名付き `icu` と `spatial` 拡張が必要。取得先がHTTPに対応しない環境では、対象環境に対応する拡張を公式配布先からHTTPSで取得できる。Linuxではディスク上の作業ディレクトリを `TMPDIR` に指定する。以下では `TMPDIR` が未設定なら `/var/tmp` に作業を分離する。入力の展開・加工物や旧版と候補のDBが同時に存在するため、作業ディスクにはそれらを置く空きも必要になる。 [公式の拡張配布](https://duckdb.org/docs/1.4/extensions/extension_distribution)

```sh
git clone https://github.com/rvo-jp/Mizume.git
cd Mizume
git checkout --detach 49441422b41d005ba328826f4e30a0712919d262
cargo build --locked --release

research_dir="$(mktemp -d "${TMPDIR:-/var/tmp}/mizume-gtfs.XXXXXX")"
upstream="$research_dir/importer"
git clone https://github.com/public-transport/gtfs-via-duckdb.git "$upstream"
git -C "$upstream" checkout --detach 74c1e819492bf115dd0d9e7d5fc50902be633dce
mkdir "$research_dir/deps"
cp benchmarks/files/gtfs_calendar/importer-deps/package*.json "$research_dir/deps/"
npm ci --prefix "$research_dir/deps" --omit=dev --ignore-scripts --no-audit --no-fund
ln -s "$research_dir/deps/node_modules" "$upstream/node_modules"
mkdir "$research_dir/tmp"
export TMPDIR="$research_dir/tmp"

node_path="$(command -v node)"
mbta_archive="$research_dir/mbta-20250521.zip"
revision_archive="$research_dir/mbta-20261120.zip"
curl -fLsS https://cdn.mbtace.com/archive/20250521.zip -o "$mbta_archive"
curl -fLsS https://cdn.mbtace.com/archive/20261120.zip -o "$revision_archive"
python3 -m benchmarks.files.gtfs_calendar.toolkit \
  --binary target/release/mizume --output "$research_dir/tools"

python3 -m benchmarks.files.gtfs_calendar.feed_update \
  --approved "$mbta_archive" --archive "$mbta_archive" \
  --sha256 0080c5e7b934984d11c077e80a7f9e4fd1e69fa26436de70ac9051b3897b94a8 \
  --importer "$upstream" --node "$node_path" --kit "$research_dir/tools" \
  --departure-check --output "$research_dir/checked.duckdb"
python3 -m benchmarks.files.gtfs_calendar.feed_update \
  --approved "$mbta_archive" --archive "$revision_archive" \
  --sha256 10b653ec53ade63049ec8606451edc4a864c2216a8e3f76fc5c59d907909faf2 \
  --importer "$upstream" --node "$node_path" --kit "$research_dir/tools" \
  --departure-check --output "$research_dir/checked.duckdb"
```

Debian aarch64でDuckDBの既定のHTTP配布先へ接続できない場合は、上の取込コマンドを実行する前に、公式の署名付き拡張をHTTPSで用意できる。別の環境では、公式の配布表から対応するプラットフォーム名を選ぶ。

```sh
extension_dir="$HOME/.duckdb/extensions/v1.4.4/linux_arm64"
mkdir -p "$extension_dir"
for extension in icu spatial; do
  if [ ! -f "$extension_dir/$extension.duckdb_extension" ]; then
    curl -fLsS "https://extensions.duckdb.org/v1.4.4/linux_arm64/$extension.duckdb_extension.gz" \
      -o "$research_dir/$extension.duckdb_extension.gz"
    gzip -dc "$research_dir/$extension.duckdb_extension.gz" > "$research_dir/$extension.duckdb_extension"
    install -m 0644 "$research_dir/$extension.duckdb_extension" "$extension_dir/"
  fi
done
```

両方の報告で `status` が `published`、`departures.status` が `matched` になる。 照合件数は `comparison.matched` と `departures.reference.lines`、`departures.candidate.lines` を上記の値と比較する。検査継承の対照を再現するには、出力先のSHA-256を記録し、後続更新のコマンドから `--departure-check` を外して再実行する。終了値1と `use --departure-check to retain the scheduled_departures check` の診断が返り、出力先のSHA-256が一致する。現行の出発案内確認だけを行う場合は、このコミットで `python3 -m benchmarks.files.gtfs_calendar.departures --help` を参照する。二つの比較用ファイルを作る旧試作はコミット [`349dda74`](https://github.com/rvo-jp/Mizume/commit/349dda74) にある。

ホストのディレクトリを共有しないDebian 13.7 aarch64の新規環境で、認証なしに公開ソース・依存・アーカイブを取得した。Rust 1.96.1、Clang 19.1.7、2 vCPU・約3 GiBで両版の発行と後続更新を再現した。macOSで得た照合件数と出発案内のSHA-256はすべて一致した。出発案内の比較は旧版102.46秒、新版27.21秒で、DuckDBの一時ディスク使用は両方0だった。選択済み検査の省略を拒否し、配置済みのDBも同じSHA-256だった。 [Debianでの再現記録](../measurements/gtfs/departure-stream/results.json)

### 暦の計算を標準モジュールで共有する

カレンダー例外のCLIが持っていた日付検査を、チェック済みの日付を返す `civil_dates` に移した。日番号と曜日を同じ日付から導ける。日付の内部表現はモジュールに閉じ、到着・出発の経過秒とは別の値として扱う。MBTAの例外161行、世紀の境界を含む日付3,292件、非妥当な日付13件で従来のCLIと同じ出力・診断を確認した。164,600行の計測では両版の中央値は約17ミリ秒だった。 [標準モジュールの型](../../stdlib/README.md#civil_dates)・[個々の計測](../measurements/gtfs/civil-dates/results.json)

整数除算の試作では、被除数の64ビットを順に処理する版と、代替式を持つ演算からネイティブ命令を生成する版を比較した。macOS arm64で、MBTAの二つのアーカイブにある685件の日付から、Python・C++・両方のMizume版が同じ日番号を求めた。685件を4,000回処理すると中央値は約1.47秒と約0.030秒だった。採用した暦モジュールでは、双方をClangの `-O2` で最適化して約0.033秒と約0.020秒だった。双方を `-O3` に変更しても、同じ日付変換でC++の `std::chrono` が約1.7倍速かった。計測には入力の読取りと取込を含めていない。 [整数除算の意味](../DESIGN.md#整数の商と余り)・[計測条件](../measurements/gtfs/civil-dates/results.json)

```sh
python3 -m benchmarks.files.gtfs_calendar.civil_date_runtime --binary "$mizume" \
  --archive "$mbta_archive" "$mbta_sha256" \
  --archive "$revision_archive" "$revision_sha256"
```

## 実際の運行予測を固定時刻表に重ねる

2026年12月1日のMBTA時刻表と、13秒間隔の公式TripUpdatesを用いて、停留所二か所の予約不要の出発を照合した。対象は固定した運行日と予定時刻の範囲。入力のSHA-256を承認し、運行日・便・停車順・停留所・初発時刻を確認する。実際の二版に時刻表の版宣言がなく、入力の組は利用側の承認に基づく。 [MBTAの取得先](https://github.com/mbta/gtfs-documentation/blob/master/reference/gtfs-realtime.md#standard-feeds)・[時刻表と予測の仕様](https://gtfs.org/documentation/realtime/reference/)

判定は直和型で表し、予定便の取消、停車省略、便または停車の更新なし、明示的な `NO_DATA`、停留所の振替、出発予測を区別する。予測時刻を持つのは対応する状態だけ。PythonにZIP・CSV・Protobufの読取りと報告の確定を任せ、判定のCライブラリを公開v0.10.0から構造操作で発行した。保存例は18件。 [試作と再現方法](https://github.com/rvo-jp/Mizume/tree/fb7ea020bdd7557e0bb5dbe51c5c8eb6937ebeee/benchmarks/files/gtfs_realtime_board)

macOS・Debianのarm64で、実データ各65件が独立したSQLiteの照合と一致した。直接の予測がある出発は38件と36件、便取消2件と停車省略12件は両版で同じだった。両版にバスの不確実性301の予測が一件あった。合成した二版では、明示的な遅延ゼロ、`NO_DATA`、振替も各9行で確認した。古い版の再送、11件の異常条件、二つの発行プロセス、置換前に開いた読者を確認した。 [入力・採点・成果物のSHA-256](../measurements/gtfs/realtime-boarding/results.json)

この試作は、対象停車に直接届いた時刻と遅延を扱う観測用のファイル処理。追加便、頻度運行、前の停車からの遅延伝播、乗客向け表示は対象外とした。現行の型と既存の時刻表・Protobuf処理で成立したため、言語を拡張する根拠には使わない。 [MBTAの予測の不確実性](https://github.com/mbta/gtfs-documentation/blob/master/reference/gtfs-realtime.md#uncertainty-values)
