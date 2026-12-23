<!-- authority: agent -->
# SPG ノード

ノードは `kind` を持つ JSON オブジェクト。型は文字列 `i32`、`i64`、`f64`、`bool`、`path`、`size`、`byte_view`、`byte_output`、レコードの `{"record":ID}`、列挙型の `{"choice":ID}`、直和型の `{"sum":ID}`。ID は正の整数。スナップショットの `nodes` は JSON オブジェクトなので、キーのみ ID の十進文字列になる。ノードの契約の実装は [model.rs](../../mizume/src/model.rs) にある。

リテラルや変数を読む式も含め、各包含ノードを使う位置は一つ。例えば `x + x` は二つの `read` ノードを作り、同じ変数 ID を参照する。関数呼び出しの関数 ID や、要求から実装への参照も共有できる。

ノードの種類と必須・任意フィールドは、変更を受け取る Rust 型から生成する。`describe {}` はノード一覧を返し、`describe {"tool":"apply"}` では編集操作とフィールドの入力スキーマを確認できる。各ノードで許される型・参照・作用は確定前に検査する。

ノードや編集の一項目だけを確認するには `describe {"kind":"fold_file","field":["output","rejected_state"]}` のようにオブジェクトのフィールド名を順に指定する。返る `fieldSchema` はその値の型と定義を含む。ほかのフィールドとの組合せを確認する場合は、全体の `inputSchema` を取得する。複数の形から選ぶ項目は、その項目まで指定して形を確認する。

## 式と局所状態

- `call` は `function` に関数 ID、`args` に評価順の引数を持つ。`args:[31,32]` は宣言順の仮引数へ対応する。`args:[{"parameter":9,"value":31},{"parameter":8,"value":32}]` は、式 31、32 を順に評価し、値を仮引数 9、8 に渡す。仮引数を ID で指定する場合は呼び出し先の全仮引数を一度ずつ指定する。Kernel は対応する型と式の包含を検査する。 [非公開署名の編集](EDITING.md#非公開関数の仮引数を並べ替える)
- `integer_division` には `operation`（`quotient` または `remainder`）、`dividend`、`divisor`、`otherwise`、`ty` を指定する。3式と結果に同じ型を使う。対応する型は `i32`、`i64`、`size`。 [評価順と範囲超過](DESIGN.md#整数の商と余り)

- `function` が `byte_view` を返すときは `borrows_from` に起点の読み取り専用引数 ID を指定する。公開 API の投影は、その位置をゼロ始まりの `result_borrows_argument` として返す。 [借用の規則](DESIGN.md#バイトバッファとファイル)
- `size` は符号なし 64 ビット整数で、十進文字列でも入力できる。`size_low_i32` は下位 32 ビットを `i32` として返す。 `size_from_u32` は `i32` のビットを符号なしの値として `size` に広げる。`i64_from_size_bits` は `size` の64ビットを符号付き整数として読み、最上位ビットが1なら負の値を返す。逆方向の `size_from_i64_bits` も同じ64ビットを維持する。どちらも算術変換や範囲検査を行わない。
- `i64` は `value` で符号付き64ビット整数を指定する。 [数値の指定](VERIFICATION.md#公開関数の戻り値を保存する)
- `f64` は十進文字列または正確なビット列から倍精度の値を作る。 [リテラルの形](VERIFICATION.md#浮動小数点の値と保存例を指定する)
- `binary` の `i32` 加減乗算は折り返す。`and` と `or` の両オペランドは `bool`、`bit_and` と `bit_xor` は `i32`、`i64`、`size`、`f64` の演算は専用の操作名で指定する。 [型と演算](DESIGN.md)
- `if_value` の `condition` は `bool`。真なら `when_true`、偽なら `when_false` の式だけを評価する。両方の式の型は `returns` と一致させる。 [利用できる型と検証](DESIGN.md#値を返す分岐)
- `i32_table` は添字を一度だけ評価する。負数、表の末尾以降、空表では指定した既定値を返す。
- `record_type` では指定順がフィールドのレイアウトになる。レコードやバイト列を所有しない直和型の値をフィールドに持てる。直和型のペイロードを経由する場合も値型の循環は `cyclic_record_type`、入れ子の深さや展開したフィールド数が上限を超える場合は `record_layout_limit` を返す。`module.opaque_records` に属する型は、外部から型付きの値として渡せる。構築とフィールドの操作は所有モジュールで行う。`record_value` では各必須フィールドに一つずつ式を対応付け、`record_field.default` がある場合はそのフィールドを省略できる。`record_get` では型に属するフィールドを選ぶ。`record_update` は `base` の一部を `fields` で差し替えた値を返す。 [レコード型とフィールドの同一性](DESIGN.md#レコード型とフィールドの同一性)
- `choice_type` は名前と数値を持つ `choice_variant` を列挙する。`choose` は一つの種類から値を作り、`choice_is` は型と種類を照合する。`choice_from_code` は既知のコードをその種類に変換し、未知の入力には指定した種類を返す。`choice_code` は明示した数値の投影。 [列挙型の意味](DESIGN.md#列挙型と表示名)
- `sum_type` の各 `sum_variant` は名前と任意の `payload` 型を持つ。`sum_value` は `sum` と `variant` を指定し、宣言に内容があれば `payload` に同じ型の式を指定する。`match_sum` は型を指定する `sum`、対象の `value`、全分岐で共通の `returns`、分岐の配列 `arms` を取る。各分岐に `variant` と `result` を指定し、任意の `alternatives` に同じ分岐を使う追加の種類 ID を列挙する。内容を読む分岐だけに `parameter` ノードを `binding` として置く。その型は分岐を共有するすべての種類の内容型に一致させる。`owned_bytes` を読むときの束縛型は `byte_view`。 [直和型の規則](DESIGN.md#直和型と全分岐の検査)・[所有する結果](DESIGN.md#バイト列を所有する結果を返す)
- `array` で繰り返し初期化を指定すると、初期化式を一度評価して全要素に同じ値を入れる。`repeat` は定数か `{"length":41,"max":1024}` を取る。後者は式41から長さを求め、上限内で作る。`load_element` の `otherwise` と `store_element` の `status` で範囲外を値として受け取れる。 [要素型・長さ・資源の規則](DESIGN.md#局所配列とランタイム境界)
- `record_projection` にレコードを読む二つの式を宣言する。`project_record` はその観測値を返し、`amend_record_projection` は観測値を一つか二つ変更したレコードを導く。 [書き戻しの規則](DESIGN.md#レコードの読み取りから書き戻しを導く)
- `binary_record_layout` にバイト上の印、フィールドと派生値の配置を宣言する。`binary_layout_family` に受理する版と更新を許す版を指定できる。同じ宣言を既存レコードの読み取りと部分更新、新しいレコードの符号化、物理幅の取得に使う。 [版を持つバイナリレコード](DESIGN.md#版を持つバイナリレコードを読む更新する)
- `array_borrow` は、`array_view_type` で宣言した型に沿って呼び出し中の配列を読み取り専用で貸す。受け手は仮引数のIDから `array_len` と `load_element` を使う。 [貸出の規則](DESIGN.md#局所配列とランタイム境界)

`discard` は `value` に指定した式を一度評価し、値を局所変数へ保存せずに捨てる。

## 範囲を指定した反復

`for_range` に `start`、`end`、`index`、`body` のノードIDを指定する。添字は `size` の仮引数で、本体と任意の `next` で読み取る。終端は範囲から外す。 [範囲と評価順](DESIGN.md#回数を範囲で指定する反復)

## バイト列とファイル

- `byte_buffer.source` は指定したパスを読み込み、`expected_contents` を添えると照合に通ったバイト列でバッファを初期化する。 [指定した内容のファイルだけを使う](FILE_IO.md#指定した内容のファイルだけを使う)
- `seal_bytes` の `buffer` に局所バッファを指定し、`owned_bytes` の戻り式として使う。`with_bytes` の `value` に呼び出しを置き、`body` 内では `with_bytes` のノードIDを読み取り専用バッファとして指定する。 [確定したバイト列の引渡し](DESIGN.md#確定したバイト列を関数から返す)
- `with_file_bytes` は取得したバイト列を `body` に提供し、名前の不在と取得不能を専用のブロックで扱う。上限超過も `on_limit` を指定すると同様に扱える。 [ファイル取得と回復](FILE_IO.md#ファイルを取得できなかった理由で処理を選ぶ)
- `with_file_input` はパスか根の相対名を一度開くか、`artifact_view` を借り、長さと読取りの範囲を `body` に提供する。`byte_buffer` と `fold_file` は `range` にスコープのID、開始位置、長さを指定して読む。 [同じファイルから指定範囲を読む](FILE_IO.md#同じファイルから指定範囲を読む)
- `file_borrow` は開いた入力を `file_view` として関数へ貸す。利用側は `with_file_input.view` で同じ入力の読み取りスコープを作れる。 [開いた入力を関数に貸す](FILE_IO.md#開いた入力を関数に貸す)
- `with_file_input.section` は親の入力から読み取れる領域を狭める。別の関数へ貸した場合も、先頭位置と長さは選んだ領域を基準にする。 [貸し出す入力を部分領域に絞る](FILE_IO.md#貸し出す入力を部分領域に絞る)
- `with_artifact` の組み立て中は `append_artifact` と `append_artifact_range` で内容を追加する。`artifact_borrow` は現在の段階に応じた追記または読み取りの権限を貸し出す。`submit_artifact` は完成した成果物を CLI 発行の候補にする。 [非公開の中間成果物](FILE_IO.md#非公開の中間成果物を段階的に作る)
- `build_artifact` は生成側で作って閉じた成果物を所有値として返す。`with_artifact_value` は受け取った値を読み取りスコープにする。 [完成した成果物を関数から受け取る](FILE_IO.md#完成した成果物を関数から受け取る)
- `with_directory_input` で指定したパスのディレクトリを開き、その有効範囲にある `byte_buffer.relative` で相対名の通常ファイルを読む。 [範囲と状態](FILE_IO.md#指定された根から相対名で読む)
- `buffer_view` はバッファを読み取り用または書き込み用に借りる。 [借用したビューを使える場所](DESIGN.md#バイトバッファとファイル)
- `view_len` は長さを `size` で返す。 `view_slice` は `start` から `end` の手前までの読み取りビューを借りる。無効な範囲は空のビューになる。`view_byte` は範囲外で −1、`view_u32_le` は4バイトを読み取れなければ指定値を返す。`view_find` は `start` 以降で `ranges` のいずれかに含まれる最初の位置を調べる。 `view_find_where` は `byte` 仮引数を持つ純粋な `predicate` が真になる最初の位置を調べる。`view_trim_where` は同じ形の述語を使い、両端の偽の区間を除いた読み取りビューを借りる。範囲を `[[0,31],[34,34]]` の形で1〜16個指定する。`view_equal` は全体または指定した二つの範囲を比較する。`view_compare` は二つのビューを符号なしバイトの辞書順で比較し、左が小さければ −1、等しければ 0、大きければ 1 を返す。片方がもう片方の接頭部の場合は短い方が小さい。`view_write_byte` は添字と値が有効な場合に書き込んで `true` を返す。 [バイト列の借用と操作](DESIGN.md)
- `view_word` は `view`、`index`、`format`、`on_short` を取る。形式は `u16_le`、`u16_be`、`u32_le`、`u32_be`。その場所に必要なバイトがそろっている場合だけ読み、足りなければ `on_short` を返す。 [バイト順と範囲](DESIGN.md#借りたバイト列の操作)
- `view_copy` は `source` 全体を `output` の `offset` へコピーする。重複を扱い、容量不足は書込み前に `false` を返す。 [コピーの規則](DESIGN.md#借りたバイト列の操作)
- `byte_view_literal` は `bytes` に 0〜255 の値を並べ、読み取り専用の `byte_view` を得る。空列も使える。 [借用と走査の設計](DESIGN.md#借りたバイト列の操作)
- `fold_view` は `view`、`initial`、更新の仮引数 `state` と `byte`、更新式 `update` を取る。借りた範囲の最後まで順に更新し、最終状態を返す。 [借用と走査の設計](DESIGN.md#借りたバイト列の操作)
- `append_repeated_byte` は値と回数を順に一度評価する。回数0でも値を検査し、範囲外または追記による上限超過は終了コード65。`truncate_bytes` は現在の長さ以下へ切り詰める。 [バイトバッファとファイル](DESIGN.md#バイトバッファとファイル)
- `append_view` は所有する `buffer` へ読み取り専用の `view` を追記する。ビューを一度評価し、範囲のバイトをそのまま末尾に加える。 [追記と借用の規則](DESIGN.md#借りたバイト列の操作)
- `fold_file` はバイトを順に取り込んで状態を更新する。保証できる範囲で、一括保持、区間ごとの処理、並列結合を使い分けられる。`status` を指定すると、成否を可変 `i32` の束縛で受け取れる。`stdin_max_bytes` が指定され、入力パスが `-` なら標準入力を読む。一行を借りる処理では `byte` に代えて `line` に最大容量と束縛を指定する。行の処理は `line.captures` で外側の読み取り値を受け取り、`line.previous` で直前の行を借り、`line.ordinal` で1始まりの行番号を受け取れる。 バイナリデータは [固定幅のブロック](FILE_IO.md#固定幅のブロックを借りる)、[状態で決める領域](FILE_IO.md#状態に応じて次の長さを指定する)、[識別子から幅を決めるレコード](FILE_IO.md#識別子ごとに幅が異なるレコードを借りる) として借りられる。 ブロックコピーでは、`output.prefix_patch`、`output.suffix_patch`、`output.on_end` で [EOF後のサイズ欄と末尾](FILE_IO.md#eofで先頭と末尾を確定する) を最終状態から求められる。`output` では `path`、検査後の標準出力を選ぶ `stdout:true`、または [CLI発行に渡す候補](FILE_IO.md#発行先を渡さずに大きな候補を作る) の `candidate:true`、組み立て中の成果物を使う `artifact` を指定できる。パス指定では `stdout_on_dash:true` で `-` を標準出力として使え、`stdout_used` で成功時に使った宛先を可変 `bool` 束縛に記録できる。 [作成と検証](FILE_IO.md#保持容量を指定してファイルを畳み込む)
- `with_line_index` は行からキーを所有する索引を構築し、成功時の範囲だけで `line_index_binding` を貸す。`line_index_flag` で登録の有無と値を照会する。 [所有するキーの上限と照会](FILE_IO.md#行のキーを所有する索引を構築する)

- `fold_line_pair` は二つのファイルから同時にLF区切りの行を借りる。行の有無とLFの有無を使って状態を更新し、次に読み進める入力を選べる。`order` は共通のキーから読み進める側と入力順の検査を導く。入力ごとの `stdin_max_bytes` を指定すれば片側を標準入力にできる。`output` は選んだ行を容量内で作り、両入力の完了後に確定する。宛先にはパス、発行候補、組み立て中の成果物を選べる。 [二入力の操作](FILE_IO.md#二つのファイルの行を借りる)

- `append_text` は指定した UTF-8 リテラルのバイトを追加し、`append_size` は `size` を符号なし十進数で追加する。`append_choice_json` は列挙値の宣言名を JSON 文字列として追加する。`write_stream` はバッファを `stdout` または `stderr` へ書く。作用照会では `stream_write` として現れる。 [入出力の意味論](DESIGN.md#バイトバッファとファイル)
- `append_json_line` は項目名と値からJSONオブジェクトを一行追加する。項目の順序は宣言順で、空の値は `null` になる。 [JSON 出力の指定](FILE_IO.md#型付きの値を-json-の一行にする)

## 外部の C 宣言と資源

C のポインタと長さは、一組のバイト引数として扱う。公開・インポート宣言は C シンボルの一意性と署名を検査する。`native_archive` はアーカイブをハッシュで固定する。C の引数順、戻り値やバイト長への対応、ターゲット別の依存は操作プロトコルに記す。 [外部の C ヘッダーから宣言を作る](C_INTEROP.md#外部の-c-ヘッダーから宣言を作る)・[版の固定](C_INTEROP.md#外部アーカイブの版を固定する)

`with_c_resource` は取得に成功した資源を範囲内で利用し、正常に範囲を出たとき解放する。取得時に読み取り専用 `byte_view` を渡せる。親資源の借用、解放結果の受け取り、解放が所有権を残す場合の回復と再試行にも対応する。 [資源の宣言と範囲](C_INTEROP.md#c-の資源を範囲内で使う)

## 実行入口と要求

`command_line` は実行入口にヘルプと任意の名前付きオプションを関連付ける。選択型の仮引数に結び付ける場合、変種名を引数に使い、`default_variant` に省略時の変種を指定できる。`positionals` に仮引数 ID を並べると、公開する位置を関数内部の引数順から独立させられる。`parsers` では文字列の位置引数から型付きの値を作る関数と成功の種類を指定できる。その入口の実行条件は `argv` で実際の引数を指定するか、`arguments` で仮引数 ID に結び付ける。 [宣言と実行条件](FILE_IO.md#ヘルプと名前付きオプションを持つ実行入口)

`command_line.output` は、戻り値を発行するCLIが受け取る専用の宛先を指定する。 [戻り値の発行](FILE_IO.md#戻り値のバイト列を発行する)

保持要求で、公開境界の動作、委譲、ファイル作用や読み取り予算を引き継ぐ。`preserve_reference` は修復候補を選ぶ条件、`preserve_result_from` と `postcondition` は確定・発行時に検査する条件として使う。`allowed_file_effects` は対象の仮引数や真偽値の条件で作用を限定できる。 [戻り値の互換性](DELIVERY.md#承認した戻り値の互換性を発行条件にする)・[出力条件](DELIVERY.md#承認した出力条件を確定に使う)・[ファイル効果の要求](FILE_IO.md#ファイル効果を照会して保存条件にする)・[読み取り上限](FILE_IO.md#読み取り上限を実行入口で指定する)

型付き入口の個数違いを検証するには、想定した個数外の `inputs` と `exit_code: 64` を指定する。テスト用のパスとファイル名は ASCII 英数字で始まる 128 バイト以内の名前とし、2 文字目以降には `.`・`_`・`-` も使える（例 `input.tsv`）。ノードの意味と確定時の条件は [具体設計](DESIGN.md) に記す。

要求の `parameter_flow` は指定した入口の仮引数と対象を結ぶ。保持する要求の `targets` に対象関数を一つ、`parameter_flow` に `sources`、`target_parameter`、`previous` を指定する。中継先の型や引数の配置は現在の呼び出しから検査する。 [保持条件と編集操作](EDITING.md#入口の引数を対象の呼び出しまで渡す)

関数例の `inputs` と `expected_result` にはレコードの `{"record":型ID,"fields":{"フィールドID":値}}` も指定できる。レコード型のフィールドには同じ形を再帰的に使う。入力には各階層の全フィールドの同じ型の値を指定し、戻り値では各階層で検証するフィールドを選べる。`c_export` を唯一の対象にする例では、実際の動的ライブラリを C ABI で呼び出してスカラー結果と、指定した長さを照合する。`byte_output` は `inputs` に `{"output":{"initial":[0],"expected":[65]}}` のように指定し、戻り値と同じ呼び出しの結果を照合する。 [設定と診断](VERIFICATION.md#戻り値と出力バッファを同時に検査する) 直和型の値には `{"sum":型ID,"variant":種類ID,"payload":値}` を使う。内容のない種類では `payload` を省略する。

`delegation:{"function":ID,"pack":{"start":0,"record":型ID,"fields":[フィールドID,フィールドID]}}` は、旧入口が指定した仮引数をレコードの各フィールドに対応付けて新しい関数を呼ぶことを検証する。 [型付きの引数移行](EDITING.md#連続する引数をレコードにまとめる)

`forbid_calls:{"modules":[モジュールID],"except_callers":[関数ID]}` は、対象関数を直接呼ぶ箇所を制限する。例外は任意。 [旧 API の利用範囲](EDITING.md#モジュール内の旧関数の直接呼び出しを制限する)

`c_import.result` の形式は `{"record":48,"returned":49,"lengths":[{"parameter":0,"field":50}]}`。`parameter` は 0 始まりのバイト引数位置。指定した引数の長さを C へ `size_t *` で渡し、呼び出し後に対応する `size` フィールドへ取り込む。C 戻り値と長さの一覧でレコードの全フィールドを一度ずつ指定する。`const_u8_bytes` と `mutable_u8_bytes` は C で `uint8_t` へのポインタを使う。 [検証と実行の範囲](C_INTEROP.md#外部-c-が更新するバイト長)

`delegation` の `{"function":ID,"argument":位置,"value":固定値}` は、指定位置に値を固定して残りの引数を順に転送する契約。C 公開宣言も委譲契約の対象にできる。 [C 入口を固定する操作](C_INTEROP.md#c-公開関数の固定引数付き入口)

`delegation` の `{"function":ID,"views":[0,1]}` は、最初の状態を指定した公開関数へ渡し、バイトビューごとの戻り値を次の状態とする契約。`views` の位置はビューだけを 0 から数える。 [C のバイト処理を組み立てる](C_INTEROP.md#c-ヘッダーからバイト処理の公開入口を作る)

`delegation` の `{"flag":ID,"when_false":ID,"when_true":ID}` は、指定の `bool` 仮引数に応じて公開関数を選び、残りの引数を順に転送する契約。 [条件分岐を生成する操作](EDITING.md#保存例から条件分岐を組み立てる)
