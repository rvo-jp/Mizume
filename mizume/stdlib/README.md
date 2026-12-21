# Mizume 標準ライブラリ
<!-- authority: agent -->

[`text.spg.json`](text.spg.json) にテキストを扱うモジュールを保存する。公開するテキスト処理は状態とバイト、または借りたバイト列を受け取る。`delimited` と `json` は `utf8` が公開する UTF-8 の遷移を使う。利用側は必要なモジュールを名前と依存範囲のハッシュで指定する。JSONの項目抽出を改訂しても、同じファイルの区切り形式やUTF-8を使うアプリは対応する依存を引き継げる。 [範囲の指定と照会](../../docs/reference/EDITING.md#別の-spg-からモジュールを取り込む)

## utf8

| 関数 | 型と役割 |
| --- | --- |
| `start_prefix`、`advance_prefix` | UTF-8 の文字境界または途中を表す `utf8_prefix` を返す。更新は現在の値と1バイトを受け取る |
| `initial`、`step` | 非公開レコード `utf8_scan` の初期値と更新値を返す。誤りが確定した状態で更新しても同じ結果になる |
| `has_error` | 不正なバイトが確定していれば `true` を返す |
| `valid_utf8` | 借りたバイト列が妥当な UTF-8 で、末尾も文字境界なら `true` を返す |
| `finish`、`error_kind` | 完了したスカラー数、終了位置、診断 `utf8_diagnostic` を調べる |

`utf8_prefix` の `complete` は文字境界、`invalid` は不正な入力を示す。各種の継続状態は RFC 3629 の許容範囲に従う。指定されたバイトが0〜255の範囲外なら `invalid` になる。途中で EOF に達することは、状態更新中のエラーと区別する。 [UTF-8 のバイト文法](https://www.rfc-editor.org/rfc/rfc3629#section-4)・[CLI の結果](../../apps/utf8-check/README.md)

## delimited

CSV と、CSV の引用規則を使う TSV の列数、引用と UTF-8 を検査する。

| 関数 | 型と役割 |
| --- | --- |
| `initial` | 新しい `delimited_state` を返す |
| `step_csv`、`step_tsv` | 状態と0〜255のバイトを受け取り、同じ型の状態を返す |
| `has_error` | これまでに内容の誤りが確定していれば `true` を返す |
| `error_kind` | 公開レポートから型付きの診断の種類を返す |
| `finish` | 最終結果 `delimited_report` を返す。走査中に誤りが確定していなければ EOF を適用する |

`delimited_state` は区間をまたいで渡し、`initial` と各更新が返した値をそのまま次に使う。この型のフィールドは所有モジュール内で操作する。引用中かどうか、現在の列数、CRLF と UTF-8 の途中状態を保持する。先頭の UTF-8 BOM はレコードに含めず、位置は元の入力のバイト数で数える。`delimited_report` は `records`、`columns`、`error`、`error_byte` を持つ。件数・列数・位置には `size` を使う。`error` の数値は同じ公開仕様を維持する。種類の判定や表示には、列挙型を返す `error_kind` を使える。名前とコードの対応は標準モジュールの `delimited_diagnostic` 宣言が定める。UTF-8 の遷移表は、既存の UTF-8 研究で使ったバイト範囲から計数処理を省き、同じ遷移を生むバイトをまとめて構成した。 [UTF-8 のバイト文法](https://www.rfc-editor.org/rfc/rfc3629#section-4)・[遷移表を使った研究](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/UTF8_REPORT.md#構築と診断の改訂)

同じ名前のモジュールを利用するには `import_module` にスナップショットのファイル名、モジュール名、SHA-256 を指定する。公開された関数とその型は取り込み先の ID で参照する。版を上げる際は旧版と新版をハッシュで固定し、`update_module` で利用先の公開 ID を引き継ぐ。ライブラリの正本はこのディレクトリの SPG、アプリ側の依存指定は固定したハッシュを含む構造操作に記録する。 [取り込みの仕様](../../docs/reference/EDITING.md#別の-spg-からモジュールを取り込む)・[利用例](../../apps/delimited-check/README.md)

同じモジュールをファイルの逐次走査と、C から借りたバイト列を走査する別のプログラムで使う。状態のフィールド配置を変更する改訂でも公開型と関数の ID を引き継ぎ、両方の観測例を照合した。解析状態の更新には、変わる項目だけを指定する [部分更新](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/DELIMITED_RECORD_UPDATE.md) を使う。後者はファイルや実行入口を持たず、C 互換の公開関数が完了したレコード数を返す。 [二つの利用形態の検査](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/files/test_delimited_check.py)

CLIの形式診断を列挙型に移すと、アプリは162ノードから108ノード、標準モジュールは426ノードから447ノードになった。既存の数値レポートを読むアプリは編集せず、版更新だけで八つの発行条件を通過した。正常な32 MiB入力の中央値は約207 msで同程度だった。 [比較データ](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/delimited-check/named-diagnostics/results.json)

`delimited` を単独で取り込んだ旧 CLI に、依存を共有する版を適用した。CLI の入口と保存条件の ID を保ち、8件の発行条件を通過した。新規の UTF-8 CLI は `utf8` だけを取り込み、保存した10件を照合した。型付きの遷移表で起きた実行時の再検査は、既定値を含むすべての出力が宣言済みとコンパイラが判定できる場合に省く。約32 MiBの入力を比較した試行では、変更後は ASCII で約9%長く、混在入力で約3%短かった。 [各試行と方法](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/delimited-check/shared-utf8/results.json)

## csv_records

`initial_csv_cursor` と `scan_csv_boundary` は引用を追跡し、最初の論理レコード境界、列数、指定列の元のバイト範囲を返す。列は1から数える。境界状態は読み取り窓をまたいで保持する。 独立に既知のデータ行を読む場合は `initial_csv_data_cursor` でデータ行から開始する。`csv_record_status` は借りたレコードのUTF-8や閉じていない引用を検査する。`csv_header_column` は検査済みの先頭レコードで、引用のエスケープを解いた名前を照合し、列番号と一致件数を返す。 検査済みの欄の開始・終端が分かっている場合は、`csv_field_equal` がCSVの引用を解いた値を指定のバイト列と照合する。`delimited` と同じ `delimited_lexing` の文法判定を使う。 [引用と改行の扱い](https://www.rfc-editor.org/rfc/rfc4180#section-2)・[生成した利用例](../../apps/csv-redact/README.md)

## csv_projection

名前で列を選ぶアプリの論理レコード検査を共有する。`initial_csv_projection(expect_header: bool)` が状態を作る。ヘッダーの検査を始めるときは `true`、外部の拒否状態を保持する初期値には `false` を渡す。`project_csv_row` は前回状態、`csv_records` の境界観測、借りたレコード、終端の有無、列名を受け取り、確定した列番号、列数、レコード数、字句と列選択の診断を更新する。`invalid_csv_projection` はどちらかの診断が確定した状態を判定する。 [同じ列検査を使う置換](../../apps/csv-redact/README.md)・[集計](../../apps/csv-key-count/README.md)


## physical_csv

`project_physical_csv(row, header, key_column, value_column)` は、LFを除いた物理行を検査し、同じ行からキー、元のCSV欄、正規化済みの行を借りるレコードを返す。列番号は1始まり。`value_column` が0なら第二列を選ばない。末尾のCRを除き、ヘッダーではBOMを扱う。欄内のLF、CR、タブや不正なUTF-8を拒否する。

`valid` は行の検査結果、`layout` は列数とキー欄の位置。`key` は両端の引用符を除いた比較用バイト列で、二重化した内部の引用符は保つ。`value` は外側の引用符も含むので、そのままCSV欄として使える。`empty_csv_field` は引用あり・なしの空の欄を判定する。 [停留所名を付ける利用例](../../apps/gtfs-stop-names/README.md)・[一件ずつ照会する利用例](../../apps/gtfs-stop-query/README.md)

## json

`check_json(line: byte_view) -> json_diagnostic` は借りたバイト列を読み、JSON の値が一つ入っているかを検査する。結果は `ok`、`invalid_json`、`invalid_utf8`、`nesting_limit`。数値や文字列の値の構築は行わず、文法を検査する。入れ子は固定容量の局所配列で64段まで追跡する。 [JSON の文法](https://www.rfc-editor.org/rfc/rfc8259#section-2)・[行と報告の扱い](../../apps/jsonl-check/README.md)

`member_span(line: byte_view, key: byte_view) -> json_member` は文法を検査し、最上位オブジェクトに一つだけ存在する指定名の値を範囲で返す。`selected` が真なら `start` と `end` が入力のバイト位置。値の文字列や数値を変換せず、入力を借りたまま扱える。`diagnostic` は発見、欠落、最上位の種別、無効な文書、指定名の重複を区別する。`missing_member` は選択前の状態を返す。 [範囲を書き出すアプリ](../../apps/jsonl-get/README.md)

## json_projection

`prepare_member(line: byte_view, key: byte_view)` は `json.member_span` の検査を一度行い、対象の値と、その前後を同じ行から借りる。抽出可否と診断は所有値として返す。選択されない場合、前半は元の行全体、後半と値は空になる。失敗の種類は `diagnostic` で区別できる。解析した範囲が不正な場合は `range_valid` が偽になり、発行を中止できる。利用側は整数範囲を扱わず、抽出では値を、マスキングでは前半と後半を使う。 [使い方と比較](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/ROW_BOUND_COLUMNS.md#抽出とマスキングで同じ解析を使う)

## ascii

`trim(source: byte_view) -> byte_view` は、ASCII の空白とタブを両端から除いた部分を借りる。行の内部、空白・タブ以外のバイトは保持する。全体が空白・タブの場合は空のビューになる。返却元は引数 `source` に固定する。 [借用の規則](../../docs/reference/DESIGN.md#バイトバッファとファイル)・[ファイルの行への適用](../../apps/line-trim/README.md)

両端の除去には、同じバイト述語をコンパイラが両端で評価する `view_trim_where` を使う。 [借用の規則](../../docs/reference/DESIGN.md#バイトバッファとファイル)

## brackets

`check_brackets(bytes: byte_view) -> bracket_report` は、ASCII の三種類の括弧を検査する。最初の誤りの種類とバイト位置を返す。対応する開き括弧があればその位置と閉じるべき種類も返す。各段の位置と閉じるべき種類を一つのレコードとして局所配列に保持する。入れ子は64段までで、括弧以外の範囲は同じ字句判定から得た検索で読み飛ばす。`initial` は検査前のレポートを返す。 [ファイルとパイプでの検査](../../apps/bracket-check/README.md)

## file_status

[`io.spg.json`](io.spg.json) の `read_kind` は、`fold_file` が返す数値の読み取り状況を `file_read_diagnostic` に変換する。成功、上限超過、入力バッファの確保失敗、ファイル操作の失敗を区別する。範囲外の数値は `read_failed` として扱う。ファイルの状態とパーサが返す診断はそれぞれ独立した型で扱う。ファイルを扱うアプリはこの同じ変換と表示名を使う。 [ファイルの読み取り状況](../../docs/reference/DESIGN.md#容量を指定したファイルの畳み込み)

`io_kind` は同じ状態コードを、読み取りと書き込みに共通の `file_io_diagnostic` にする。容量超過を `limit_reached`、入出力の失敗を `io_failed` として表示する。 [出力の選別と置換](../../apps/jsonl-salvage/README.md)

### cli_io

`report_io_status(status: i32) -> i32` は、正の入出力状態を `io_kind` で分類し、`{"error":"limit_reached"}` のようなJSON一行を標準エラーへ書く。0以下では出力を発生させず、受け取った状態をそのまま返す。呼び出し側で発生したデータや位置の診断は、利用するCLIの契約に従って生成する。 [利用例](../../apps/line-trim/README.md)・[標準モジュール](io.spg.json)


## decimal

[`numeric.spg.json`](numeric.spg.json) の `parse_unsigned_checked(bytes: byte_view) -> decimal_result` は、1桁以上のASCII十進数字を符号なし64ビット値へ変換する。先頭の0を許す。成功時の `parsed` だけが `size` の値を持つ。空、数字以外のバイト、または途中で64ビットの範囲を超える場合は、最初に検出した `invalid_decimal` または `size_overflow` を返す。入力は読み取り専用に借りる。

従来の `parse_unsigned` は同じ変換を呼び出し、従来の `unsigned_decimal` レコードへ投影する。成功時の `diagnostic` は `ok`。失敗時は理由と値0を返す。どちらの入口も同じ16件の入力を保存している。 [指定したJSONの数値を集計する](../../apps/jsonl-sum/README.md)・[直和型の規則](../../docs/reference/DESIGN.md#直和型と全分岐の検査)

## uleb128

`decode_uleb64(bytes: byte_view, offset: size) -> uleb128_word` は、指定位置から10バイト以内の符号なしLEB128を読む。結果の `status` で最短形式 `decoded`、同じ値を表す非最短形式 `noncanonical`、打切り `truncated`、桁あふれ `overflow` を区別する。復号できた場合は `next` と `value` が次の位置と整数値。受理する形式は利用側が選ぶ。 [標準モジュール](numeric.spg.json)・[PMTilesでの利用](../../apps/pmtiles-tile/README.md)

## little_endian

[`numeric.spg.json`](numeric.spg.json) の `read_u64_le(bytes: byte_view, offset: size, on_short: size) -> size` は、借りたビューの指定位置から8バイトの符号なしリトルエンディアン整数を読む。任意のバイト境界から読める。位置が範囲外か、末尾までに8バイト揃わなければ `on_short` を返す。 [ZIPでの利用](../../apps/zip-member/README.md)・[PMTilesでの利用](../../apps/pmtiles-vector-properties/README.md)

## fixed_decimal

[`numeric.spg.json`](numeric.spg.json) の `parse_fixed_unsigned(bytes: byte_view, fractional_places: size) -> decimal_result` は、非負のASCII十進値を指定した小数桁の整数へ変換する。整数部には1桁以上の数字が必要。小数点を使うときは小数部にも1桁以上を指定し、指定の小数桁を超える場合は `invalid_decimal` を返す。たとえば2桁指定で `2.4` と `2.40` はどちらも240になる。`fractional_places` は0〜19。符号、空白、指数を含む入力を拒否し、64ビットで表現できる値を超える場合は `size_overflow` を返す。

整数部は `decimal` の解析を使う。元のモジュールの依存ハッシュを維持し、利用者は桁の指定と実行例を追加して固定小数点を使える。 [運賃への適用](../../apps/gtfs-fare-check/README.md)

## elapsed_time

[`numeric.spg.json`](numeric.spg.json) の `parse_hms(input: byte_view) -> elapsed_time_result` は、時・分・秒を表す非負のASCII値を符号なし64ビットの経過秒へ変換する。時は1桁以上で、分と秒は2桁の00〜59。24時間以降と先頭の0を受け付ける。成功時の `seconds` だけが値を持ち、書式の誤りと範囲超過を区別する。

時の部分は `decimal` で検査する。浮動小数点、日付、暦やタイムゾーンの演算は含まない。入力欄の省略や、接続先のより狭い範囲は利用側の型と検査で扱う。 [GTFSの経過秒の利用例](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/GTFS_CALENDAR_INGEST.md#停車時刻の経過秒を照合する)

## civil_dates

[`numeric.spg.json`](numeric.spg.json) の `parse_yyyymmdd(input: byte_view)` は、8桁のASCII入力を先発グレゴリオ暦の0001年から9999年として検査する。戻り値は、値のある `calendar_day` と `invalid_day` の直和型。日付はモジュールが構築する `civil_day` で、内部の値を直接変更できない。

`ordinal(day)` は0001年1月1日を1とする日番号、`weekday_monday_zero(day)` は月曜を0とする曜日を返す。変換は整数演算で行う。日付に時刻やタイムゾーンが必要な場合は、利用側で運行地域と経過時間を指定する。 [日付の検査に使うCLI](../../apps/gtfs-calendar-check/README.md)

## gtfs_stop_metadata

`initial_metadata_scan` が停留所の行検査を初期化する。`prepare_metadata_row` は現在行から比較用のIDと元のCSV欄を借り、`check_metadata_row` は現在の表の列配置と入力条件や名前の照合結果を使って状態を更新する。読み取る表と索引の所有は利用側が指定する。`diagnose_stops`、`diagnose_stop_times`、`diagnose_stop_requests` がそれぞれの表の診断と終了値を組み立てる。 [解析コンポーネント](gtfs_stop_metadata.component.json)・[CSVへの名前の付加](../../apps/gtfs-stop-names/README.md)・[個別照会](../../apps/gtfs-stop-query/README.md)

## gtfs_route_rows

`prepare_csv` は現在行の識別子、バイト列、列の配置を借用レコードへ投影し、`next_row` は前の状態と索引照会の結果からヘッダー・列数・便参照を検査する。`route_flag` で一路線との一致を調べ、`route_group_key` は検査済みの行から指定列の識別子を借りる。入力に対する診断の名前は `trip_scan_diagnostic` で取得する。 [行解析コンポーネント](gtfs_route_rows.component.json)・[一つの路線](../../apps/gtfs-route-count/README.md)・[全路線](../../apps/gtfs-route-tally/README.md)

## gtfs_stop_time_rows

初期状態を `initial_stop_time_projection()` から得て、`scan_stop_time_line` に前の状態、借りた行、レコード番号、行終端の有無を渡す。ヘッダーから列を解決し、停車順、到着・出発時刻、識別子の範囲と診断を返す。後続の処理は `schedule_time` の値から、経過秒を持つ時刻と欠落を扱える。 [行解析コンポーネント](gtfs_stop_time_rows.component.json)・[比較と変換](../../apps/gtfs-stop-times/README.md)・[出発時刻で抽出](../../apps/gtfs-departure-window/README.md)

`initial_stop_time_certainty()` と `scan_stop_time_line_with_timepoint` は、同じ停車行の解析に `timepoint` の観測を加える。追加の真偽値の引数で観測を有効にすると、未指定、概算、正確、不正な値、列の重複が区別される。表全体に関係する採用規則は利用側で決める。 [時刻の精度で抽出](../../apps/gtfs-departure-window/README.md)

## binary_stl

[`mesh.spg.json`](mesh.spg.json) の `empty_stl_scan()` から始め、`consume_stl_block(state, block)` に84バイトのヘッダー、続けて50バイトの三角形を渡す。正常なEOFで短い末尾があれば、その断片を渡す。検査状態は不透明なレコードで、ヘッダー、三角形の数や診断を利用側で直接書き換えられない。 [固定幅の借用](../../docs/reference/FILE_IO.md#固定幅のブロックを借りる)

`stl_scan_failed` は途中の明示的な検査エラーを、`stl_scan_accepts` はEOFまで揃ったときの成否を返す。`describe_stl_scan` は同じ判定から診断、三角形数、該当時の位置を返す。`unobserved_stl_scan()` は、明示的な不正データと入出力失敗を区別するため、拒否時の状態を受け取る変数を初期化する。 [検査](../../apps/stl-check/README.md)・[保存](../../apps/stl-export/README.md)

## PCM

[`pcm.spg.json`](pcm.spg.json) の `pcm` は、最大16 MiBの整数PCMを借りる。`pcm_peak_le(samples, bits)` は `8`、`16`、`24`、`32` ビットに対応し、無音値からの差の絶対値の最大を `size` で返す。8ビットは中心128の符号なし、16〜32ビットはリトルエンディアンの符号付き。サンプルがない場合は0で、未対応の幅、端数のバイト、上限超過は `4294967296` を返す。フレームとチャンネルは利用側で扱う。 [WAVEでの使用](../../apps/wav-layout/README.md)・[PCM8の中心値](https://learn.microsoft.com/en-us/windows/win32/multimedia/devices-and-data-types#pcm-waveform-audio-data-format)

### pcm_format

`check_pcm_geometry(channels, sample_rate, bits_per_sample)` はWAVEの整数PCMの形式情報を返す。`sample_bytes` は8、16、24、32ビットをそれぞれ1、2、3、4バイトに対応付け、未対応の幅で0を返す。`frame_bytes` と `byte_rate` はチャンネル数とサンプルレートから導く。チャンネル数とフレーム幅は16ビット、サンプルレートとバイトレートは32ビットの符号なし整数に収まり、いずれも正の値を求める。条件を満たせない場合は `frame_bytes` と `byte_rate` がともに0になる。`sample_bytes` は幅そのものの判定を保存する。 [読取り](../../apps/wav-layout/README.md)・[生成](../../apps/wav-wrap/README.md)

### wave_speakers

[`pcm.spg.json`](pcm.spg.json) の `wave_speakers` は、6チャンネルのWAVE拡張PCMの配置名をマスクと同じ列挙型で宣言する。`decode_wave_speakers(channels, mask)` は、6チャンネルの `0x3f` を `rear`、`0x60f` を `side` とする。それ以外は `unspecified` を返す。`choice_code` で定義したマスクを取り出せる。 [読取り](../../apps/wav-layout/README.md)・[生成](../../apps/wav-wrap/README.md)・[WAVEFORMATEXTENSIBLE](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ksmedia/ns-ksmedia-waveformatextensible)

### wave_scan

[`wave_scan.component.json`](wave_scan.component.json) は RIFF/WAVE PCM の検査状態と報告を定める。`initial_wave_scan` の引数でピークの計算を選ぶ。`required_wave_span` が次に必要なバイト数を返し、`consume_wave_span` に借りた範囲と要求を満たし終えたかを渡す。範囲は要求の完了まで分割できる。ピークを計算する場合、PCM の途中でサンプルを分けない。`is_wave_sample_span` は次の範囲が PCM データかを返す。

`wave_scan_failed` は途中で確定した形式違反を返す。終端では `finish_wave_scan` の成功を確認してから、`wave_scan_report` の公開レコードを使う。解析途中の状態はモジュールが保持し、報告項目の名前・型・順序は公開レコードに定める。 [レイアウトとピークの確認](../../apps/wav-layout/README.md)・[生成元の PCM との照合](../../apps/wav-source-audit/README.md)

### wave_write と wave_audit

[`wave_write.component.json`](wave_write.component.json) の `wrap_pcm_wave` は、入力PCMと指定した形式からWAVEを生成する。`parse_wave_length` は申告長または `auto` を読み取る。`automatic_pcm_length` と `default_wave_layout` は、長さをEOFで確定する通常PCMの設定を返す。

[`wave_audit.component.json`](wave_audit.component.json) の `inspect_wave_source` は、WAVEの形式、指定されたPCMとサンプル全体の一致、指定されたピーク上限を調べる。呼び出し元は成功時の報告レコードを受け取り、標準出力への表示や成果の発行を決める。失敗の診断は標準エラーへ出す。 [WAVEの生成](../../apps/wav-wrap/README.md)・[単独での照合](../../apps/wav-source-audit/README.md)

### crc32

[`png_scan.spg.json`](png_scan.spg.json) の `crc32` は、PNGとZIPが使うIEEE CRC-32の更新を共有する。`update_crc32_byte(state, octet)` は内部の32ビット状態と1バイトを受け取る。初期状態と末尾の排他的論理和には全ビットが立った値を使う。 [PNGの検査](../../apps/png-chunks/README.md)・[ZIPの生成](../../apps/zip-store/README.md)

## sha256

[`sha256.spg.json`](sha256.spg.json) の `sha256_start()` は不透明な初期状態を返す。`sha256_absorb_block(state, block)` は64バイトを吸収する。正常なEOFで64バイト未満の末尾を渡すと確定する。末尾がなければ最後に `sha256_finish(state)` を呼ぶ。確定後の `sha256_finish` は同じ状態を返す。64バイトより長いブロック、確定後のブロック、または合計が2⁶¹バイトに達する入力は失敗状態にする。

`sha256_ready(state)` が真のとき、`sha256_word(state, index)` の添字0〜7から8個の32ビット語を得る。各語のビッグエンディアン表現を連結したものがダイジェスト。未確定、失敗、または添字範囲外では `sha256_word` は0を返す。利用側は値の取得前に状態と範囲を確認する。 [ファイルと標準入力の例](../../apps/sha256-file/README.md)・[FIPS 180-4 §6.2](https://nvlpubs.nist.gov/nistpubs/FIPS/NIST.FIPS.180-4.pdf)

### sha256_view

`sha256_hash_view(bytes: byte_view)` は渡された範囲のバイトを借り、確定したSHA-256状態を返す。空の範囲も確定し、2⁶¹バイト以上では失敗状態を返す。GTFSのグラフ、ZIPの展開済みメンバー、PMTilesの圧縮タイルと配布マニフェストの照合に使う。元のファイルや記憶領域の所有権は呼出し側にある。 [借用ビューの規則](../../docs/reference/DESIGN.md#借りたバイト列の操作)

### sha256_chunks

`sha256_absorb_view(state, bytes)` は借りた範囲を順に吸収した状態を返す。途中の範囲は64バイトの倍数にする。64バイト未満の末尾があれば最後のブロックとして確定する。最後の範囲も64バイトの倍数なら `sha256_finish` で確定する。ファイルの終端と記述子の終了状態は、入力スコープを閉じて確認する。 [範囲を順に読む検査CLI](../../apps/tree-content-audit/README.md#大きなファイルを含む配布物の照合)

### sha256_approval

`parse_expected_digest` は64桁の大文字・小文字の16進SHA-256を読み、不透明な `Sha256ExpectedDigest` を返す。`expected_digest_valid` で成否を調べられる。CLIの位置引数には `parse_cli_digest` と成功変種 `valid_digest` を指定し、入力を開く前に形式を検査する。`digest_matches` はSHA-256状態を確定して、承認したダイジェストと照合する。 [読みながら承認する例](../../apps/sha256-export/README.md)・[展開後に承認する例](../../apps/zip-member/README.md)

## PNG

[`png_scan.spg.json`](png_scan.spg.json) の `png` は、PNGの署名・チャンク境界・順序・CRCを検査する状態を保持する。利用側は `start_png_scan` で状態を作り、`required_png_span` が返す長さを借り、`consume_png_span` に渡す。 `png_scan_failed` は途中で確定した形式違反、`finish_png_scan` はEOF時点の診断と報告を返す。 `unobserved_png_scan` は、別に保存する拒否状態の初期値に使う。 [検査CLI](../../apps/png-chunks/README.md)・[検査付き保存](../../apps/png-export/README.md)

## source_tar

[`source_tar.spg.json`](source_tar.spg.json) はGitのソースtarに使うUSTARの検査を共有する。`source_tar_extent_valid(extent)` が全体長を検査する。`source_tar_member(header, extent, offset, members)` は512バイトのヘッダーから、種別、モード、サイズ、次の位置、名前と接頭辞の長さを返す。種別は通常ファイル・ディレクトリ・リンク・PAXの各種別バイト、形式違反は `-1`、終端候補は `-2`。PAXと終端では指定された範囲を読み、`source_tar_comment_valid` または `source_tar_padding_valid` で確認する。

モジュールは借りたバイト範囲を検査する。ファイルの開閉、何を読み足すか、累計の読取り予算、結果の保存は利用側が管理する。 [非圧縮の一覧](../../apps/tar-manifest/README.md)・[gzip二版の比較](../../apps/release-diff/README.md)

`source_tar_member_with_limit(header, extent, offset, members, member_limit)` は利用側が `size` 型で件数上限を指定する入口。メンバーを認めるには、それまでに数えた件数が上限未満であることを求める。上限0ではメンバーを拒否する。Gitの先頭PAXと終端候補には同じ規則を使う。`source_tar_member` は8,192件を指定する。 [異なる上限での比較](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/LARGE_RELEASE_ARCHIVES.md#通常と大容量を同じ構造から発行する)

## PMTilesのベクトルタイル

[`pmtiles_mvt.spg.json`](pmtiles_mvt.spg.json) は、座標、読み取る範囲、圧縮タイルの承認とUTF-8検査を提供する。PNG抽出と属性CLIは同じ `pmtiles.tile_index` をモジュールのSHA-256で固定する。属性CLIは `pmtiles_ranges` と `approved_mvt_payload` も取り込む。Cのホストは同じSPGからCヘッダーと静的ライブラリを発行でき、属性CLIと同じ範囲計画を使う。対応形式と容量は [属性CLIの契約](../../apps/pmtiles-vector-properties/README.md#対応する入力と保存) を参照する。

提供側SPGは、発行時に取り込んだ数値・SHA-256・UTF-8の実装も固定している。それらの更新は [数値](numeric.spg.json)、[SHA-256](sha256.spg.json)、[テキスト](text.spg.json) の各標準モジュールから行う。ベクトル用の計画を改訂する場合は提供側SPGを構造操作で編集し、保持条件を検証してから、利用側のモジュール承認値を更新する。最初のSPGを構築した手順は履歴から再現できる。 [実測と初期構築](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/POSITIONED_FILE_INPUT.md#一つのspgからローカル版とhttps版を発行する)
