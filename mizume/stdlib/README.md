# Mizume 標準ライブラリ
<!-- authority: agent -->

| 正本 | 公開する処理 |
| --- | --- |
| [`text.spg.json`](text.spg.json) | 借用バイト列の UTF-8、CSV・TSV、JSON の解析、ASCII の整形 |
| [`numeric.spg.json`](numeric.spg.json) | 整数・固定小数点・日付・経過時間の解析、符号付き整数の厳密な合計、バイナリ数値の読取り |
| [`io.spg.json`](io.spg.json) | 入出力で返る状態を、データの解析結果と区別できる型付き診断へ変換 |
| [`archive.spg.json`](archive.spg.json) | 名前と読み取り専用の成果物から、移植可能な USTAR の通常ファイルを追記する |
| [`sha256.spg.json`](sha256.spg.json) | ファイルや借用範囲の SHA-256。ネイティブ生成の正しさを検査する入力にも使う |

借用範囲と不透明な状態を通じて複数の実行入口から使える共通処理を置く。関数、型、保存条件の正本は各 SPG。 `overview` で必要なモジュールの契約を照会し、依存範囲を固定して取り込む。 [モジュールの取り込みと更新](../../docs/reference/MODULES.md#別の-spg-からモジュールを取り込む)

## 呼び出し時の条件

- `delimited` の入力は0〜255のバイト。走査中は `initial` から得た状態を各更新へ渡し、EOF で `finish` を呼ぶ。先頭の BOM はレコードに含めず、診断位置は元の入力のバイト数で数える。`csv_records` の列番号は1始まり。
- `json.check_json` は借用範囲を一つの JSON 値として検査し、入れ子は64段まで扱う。`member_span` が返す位置は入力のバイト位置で、対象は最上位オブジェクトの一意の項目。
- `ascii.trim` は入力の両端からASCIIの空白とタブを除いた範囲を借りる。
- `decimal.parse_unsigned_checked` はASCII十進数字の非空列を扱い、無効な入力と64ビットの桁あふれを区別する。`decimal.parse_signed_checked` はASCIIの符号一つと十進数字を受け付け、`parsed(i64)`、`invalid_decimal`、`i64_overflow` を返す。符号は省略できる。数字以外が含まれる入力には、途中の値が範囲を超えていても `invalid_decimal` を返す。`elapsed_time.parse_hms` は24時間以降を経過時間として受け付ける。`uleb128.decode_uleb64` は最短形式と同じ値を表す非最短形式を区別する。
- `signed_total` は `empty` から始め、`add` で `i64` を加える。各区間の状態は `merge` で合成できる。最大 `2^64−1` 個の入力を固定サイズの不透明な状態で集計し、加算順や区間の分け方によらず厳密な和を求める。`finish` が `represented(i64)`、`out_of_range`、`too_many_inputs` を返す。範囲検査は最終値に対して行う。
- `file_status` は入出力の状態を型付き診断に変換する。`cli_io.report_io_status` は正の状態値で診断を標準エラーへ書き、状態値をそのまま返す。
- `ustar.append_regular_member` は追記先、読み取り専用の内容、名前を受け取る。名前は1〜100バイトのASCII英数字・`_`・`-`・`.` で、先頭に `.` は使えない。内容は `2^33−1` バイト以下。表現できない入力には書き込みをせず `false` を返す。`true` は追記を試みたことを表し、書き込み失敗は追記先を所有する `with_artifact` が受け取る。名前の重複は呼出側が管理する。最後に `ustar.end_of_archive` が返す終端を一度追加する。 [POSIX の USTAR 形式](https://man7.org/linux/man-pages/man1/pax.1p%40%40posix-man-pages.html)・[成果物の貸出](../../docs/reference/FILE_PUBLICATION.md#非公開の中間成果物を段階的に作る)
- `sha256_absorb_block` は64バイトを吸収し、短い最終ブロックならその場で確定する。短い末尾がなければ `sha256_finish` を呼ぶ。`sha256_ready` が真になってから、8個のワードをビッグエンディアンで連結する。
