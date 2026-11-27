# SPG ノード

ノードは `kind` を持つ JSON オブジェクト。型は文字列 `i32`、`bool`、`path`、`size`、`byte_view`、`byte_output`、またはレコードの `{"record":ID}`。ID は正の整数。スナップショットの `nodes` は JSON オブジェクトなので、キーのみ ID の十進文字列になる。ノードの契約の実装は [model.rs](../src/model.rs) にある。

リテラルや変数を読む式も含め、各包含ノードを使う位置は一つ。例えば `x + x` は二つの `read` ノードを作り、同じ変数 ID を参照する。関数呼び出しの関数 ID や、要求から実装への参照も共有できる。

| 役割 | `kind` | フィールド |
| --- | --- | --- |
| C 公開宣言 | `c_export` | `symbol`（プロジェクト内で一意の ASCII 名、英字か下線で始まり、以後は数字も可）、`function`（モジュール公開関数 ID）、`arity`（全引数・戻り値が `i32` の引数個数）または `signature`（例 `{"params":["const_bytes","u32"],"returns":"u32"}`）の一方。スカラーは `i32`、`u32`、`size`。バイト引数は C のポインタ・長さの組を `byte_view` または `byte_output` に束ねる。`signature` には任意の `result`（C の戻り値と更新する長さの対応表）と `layout`（C 側の引数順と、符号付き長さへの `on_negative_length`）を併記できる。 [宣言と利用側の条件](PROTOCOL.md#c-の利用側へバイト長を返す) |
| C インポート宣言 | `c_import` | `symbol`（公開宣言を含む全 C シンボルの中で一意）、`signature`（C 公開宣言と同じ型）、任意の `archive`（静的アーカイブ）、任意の `result`（C が更新する長さを含むレコード）、任意の `non_null_empty`（空のとき有効なアドレスを渡すバイト引数位置）。`borrow` を指定すると、宣言した資源のポインタとアーカイブを使う。任意の `layout` は [C の引数順と長さの幅](PROTOCOL.md#c-の引数の順序と長さの幅を指定する) を表す。 |
| C 資源宣言 | `c_resource` | `c_tag`（C 構造体タグ）、`acquire`（取得シンボル）、任意の `acquire_params`（`i32`・`u32`・`size` の配列）、`release`（解放シンボル）、任意の `release_returns`（`i32`・`u32`・`size`、省略時は `void`）、任意の `archive`。 [宣言と範囲](PROTOCOL.md#c-の資源を範囲内で使う) |
| ネイティブ依存 | `native_archive` | `name`（表示名）と `sha256`（単一アーカイブの SHA-256）または `targets`（ターゲット名から SHA-256 への対応）。他の C 宣言の `archive` から `{"dependency":ID}` で参照する。 [版の共有](PROTOCOL.md#外部アーカイブの版を固定する) |
| レコード型 | `record_type` | `name`、`fields`（レイアウト順の `record_field` ID 配列）。型を参照する値は `{"record":型ID}` を使う。 |
| フィールド | `record_field` | `name`（同じ型の中で一意）、`ty`（`i32`・`bool`・`size`）。 |
| モジュール | `module` | `name`、`functions`（所属関数 ID 配列）、`exports`（公開する所属関数 ID 配列） |
| 関数 | `function` | `name`、`params`（ID 配列）、`body`（ブロック ID）、`returns`（型）、`result`（式 ID） |
| パラメータ | `parameter` | `name`、`ty` |
| ブロック | `block` | `statements`（ID 配列） |
| 文 | `let` | `name`、`ty`、`value`（式 ID） |
| 文 | `set` | `binding`（局所変数 ID）、`value`（式 ID） |
| 文 | `array` | `name`、`ty`（要素の型）、`elements`（初期化式 ID 配列）。任意の `repeat`（0～2,147,483,647）を指定すると、式を 1 個だけ渡し、その値で全要素を初期化する。 |
| 文 | `store_element` | `array`（配列宣言 ID）、`index`、`value`（式 ID） |
| 文 | `byte_buffer` | `name`、任意の `source`（`path` 式 ID。省略時は空バッファ） |
| 文 | `append_byte`、`append_i32` | `buffer`（バッファ宣言 ID）、`value`（`i32` 式 ID。1 バイトまたは十進文字列を追記） |
| 文 | `append_repeated_byte` | `buffer`（バッファ宣言 ID）、`value`、`count`（`i32` 式 ID）。値と回数を順に 1 回ずつ評価し、同じバイトを回数分追記する。値は 0～255、回数は非負。範囲外や追記後の 8 MiB 超過は終了コード 65。回数 0 でも値を検査する。 |
| 文 | `truncate_bytes` | `buffer`（バッファ宣言 ID）、`length`（`size` 式 ID）。初期化済みの現在の長さ以下に切り詰める。長さを増やす指定は終了コード 65。 |
| 文 | `save_bytes` | `buffer`（バッファ宣言 ID）、`path`（出力先の式 ID） |
| 文 | `if` | `condition`（式 ID）、`then_block`、`else_block`（ブロック ID） |
| 文 | `while` | `condition`（式 ID）、`body`（ブロック ID） |
| 文 | `with_c_resource` | `resource`（C 資源宣言 ID）、任意の `args`（取得引数の式 ID 配列）、`body`（取得成功時のブロック）、`on_unavailable`（ヌル時のブロック）。成功側から通常どおり出ると、同じ資源を解放する。 |
| 式 | `i32`、`bool` | `value`（整数または真偽値） |
| 式 | `size`、`size_low_i32` | `size.value` は符号なし 64 ビット整数リテラル（macOS arm64、十進文字列も可）。`size_low_i32.value` は `size` 式 ID。下位 32 ビットを `i32` として返す。 |
| 式 | `view_len`、`view_byte` | `view_len` は `view`（`byte_view` または `byte_output` 式 ID）の長さを `size` で返す。`view_byte` は `byte_view` と `index`（`size` 式 ID）を取り、0～255 の `i32`、範囲外は −1 を返す。 |
| 式 | `buffer_view` | `buffer`（バッファ宣言 ID）、任意の `writable:true`。現在のバイト列を `byte_view` または書き込み用の `byte_output` で借りる。呼び出しの直接の引数か、ビュー操作の直接の `view` に限る。 |
| 式 | `view_u32_le` | `view`（`byte_view` 式 ID）、`index`（`size` 式 ID）、`on_short`（`i32` リテラル）。4 バイトをリトルエンディアンのビット列として `i32` で返す。4 バイト残っていなければ読み取りを行わず `on_short` を返す。 |
| 式 | `view_equal` | `left`、`right`（`byte_view` 式 ID）を比較する。`range` を指定した場合は `left_offset`、`right_offset`、`length`（各 `size` 式 ID）で二つの範囲を選ぶ。結果は `bool`。 |
| 式 | `view_write_byte` | `view`（`byte_output` 式 ID）、`index`（`size` 式 ID）、`value`（`i32` 式 ID）。添字が範囲内で値が 0～255 なら書き込んで `true`、それ以外は `false`。 |
| 式 | `record_value` | `record`（型 ID）、`fields`（`{"field":フィールドID,"value":式ID}` の順序付き配列、すべてのフィールドを一度ずつ指定）。 |
| 式 | `record_get` | `value`（レコード式 ID）、`field`（同じ型のフィールド ID）。 |
| 式 | `read` | `binding`（パラメータまたは局所変数 ID） |
| 式 | `i32_table` | `index`（`i32` 式 ID）を一度評価し、0 始まりの不変な `values`（`i32` リテラル列）を引く。負数、末尾以降、空表では `default`（`i32` リテラル）を返す。 |
| 式 | `load_element` | `array`（配列宣言 ID）、`index`（式 ID） |
| 式 | `array_len` | `array`（配列宣言 ID） |
| 式 | `byte_at`、`byte_len` | `buffer`（バッファ宣言 ID）、`byte_at` は `index`（`i32` 式 ID）も指定。戻り値は `i32` |
| 式 | `fold_file` | `path`（`path` 式 ID）、`initial`（初期状態の式 ID）、`state`（この式が包含する状態のパラメータ ID）、`byte`（この式が包含する `i32` パラメータ ID）、`update`（状態と同じ型の式 ID）、`max_buffer_bytes`（入力バッファの確保上限、1～8,388,608 バイト）。状態はスカラーかスカラーのレコード。読み込み順に状態を更新し最後の状態を返す。 [作成と検証](PROTOCOL.md#保持容量を指定してファイルを畳み込む) |
| 式 | `binary` | `op`（`add`、`subtract`、`multiply`、`bit_xor`、`logical_shift_right`、`rotate_left`、`less_than`、`equal`、`and`、`or`）、`left`、`right`（式 ID）。`size_add`、`size_subtract`、`size_shift_right`、`size_less_than` は `size` 同士の演算。`and` と `or` の両オペランドは `bool` |
| 式 | `call` | `function`（関数 ID）、`args`（式 ID 配列） |
| 式 | `unsafe_c_call` | `import`（C インポート宣言 ID）、`args`（署名と型・順番を合わせる式 ID 配列）。インポートの `result` があれば型付きレコードを返す。資源を借用する呼び出しは、対応する `with_c_resource` の ID を `scope` に指定する。外部リンク用オブジェクト、または版を固定した実行ファイル・動的ライブラリ・関数例で呼び出せる。 |
| 式 | `hole` | `ty` |
| 要求 | `requirement` | 任意の `retained`（要求を通常編集から保護）、任意の `preserve_reference`（保持付き要求が指定する公開関数で、曖昧な履歴修復に旧版の結果を使う）、任意の `preserve_result_from`（承認した Git コミットと、純粋な公開関数一つまたはモジュールの旧公開関数すべてについて、スカラーとレコードの結果を全入力で比較）、任意の `postcondition`（`commit` と `predicate` で承認済みの真偽値関数を指定し、公開関数一つに全入力で適用）、`statement`（自然言語）、`targets`（実装ノード ID 配列）、任意の `delegation`（`{"function":ID,"default":3}`、`{"function":ID,"project":ID}`、`{"function":ID,"field":ID}`。引数の転送と既定値または結果の投影を確定時に検証）、任意の `expected_result`（公開関数または C 公開宣言 1 個の戻り値）。公開関数の例には任意の `substitute`（検証時にだけ適用する `{"function":ID,"replacement":ID}`）を指定可能。または `exit_code`（0～255）、任意の `inputs`（CLI は整数・真偽値・パス名。関数例では整数・真偽値・バイト配列・`{"size":値}`）、任意の `files`（`setup` と `expect` のファイル名マップ、UTF-8 文字列、0～255 の整数配列、または同じバイトを繰り返す `{"byte":128,"count":1048576}`。各内容は展開後 8 MiB まで。`expect` の `null` は不存在）、任意の `allowed_file_effects`（関数またはモジュールの公開関数に許可する `read`・`write`。空配列で両方を禁止し、`{"effect":"write","argument":0}` で各関数の引数位置、関数指定の `parameter` で仮引数 ID を限定）、任意の `file_read_limits`（実行入口の `max_bytes` と任意の `parameter`・`scope`。`parameter` なしなら入口全体。既定は `per_read`、累計は `per_invocation`） |

型付き入口の個数違いを検証するには、想定した個数外の `inputs` と `exit_code: 64` を指定する。テスト用のパスとファイル名は ASCII 英数字で始まる 128 バイト以内の名前とし、2 文字目以降には `.`・`_`・`-` も使える（例 `input.tsv`）。ノードの意味と確定時の条件は [具体設計](DESIGN.md) に記す。

要求の `parameter_flow` は指定した入口の仮引数と対象を結ぶ。保持する要求の `targets` に対象関数を一つ、`parameter_flow` に `sources`、`target_parameter`、`previous` を指定する。中継先の型や引数の配置は現在の呼び出しから検査する。 [保持条件と編集操作](PROTOCOL.md#入口の引数を対象の呼び出しまで渡す)

関数例の `inputs` と `expected_result` にはレコードの `{"record":型ID,"fields":{"フィールドID":値}}` も指定できる。入力には全フィールドの同じ型の値を指定し、戻り値では検証するフィールドを選べる。`c_export` を唯一の対象にする例では、実際の動的ライブラリを C ABI で呼び出してスカラー結果と、指定した長さを照合する。`byte_output` は `inputs` に `{"output":{"initial":[0],"expected":[65]}}` のように指定し、戻り値と同じ呼び出しの結果を照合する。 [設定と診断](PROTOCOL.md#戻り値と出力バッファを同時に検査する)

`delegation:{"function":ID,"pack":{"start":0,"record":型ID,"fields":[フィールドID,フィールドID]}}` は、旧入口が指定した仮引数をレコードの各フィールドに対応付けて新しい関数を呼ぶことを検証する。 [型付きの引数移行](PROTOCOL.md#連続する引数をレコードにまとめる)

`forbid_calls:{"modules":[モジュールID],"except_callers":[関数ID]}` は、対象関数を直接呼ぶ箇所を制限する。例外は任意。 [旧 API の利用範囲](PROTOCOL.md#モジュール内の旧関数の直接呼び出しを制限する)

`c_import.result` の形式は `{"record":48,"returned":49,"lengths":[{"parameter":0,"field":50}]}`。`parameter` は 0 始まりのバイト引数位置。指定した引数の長さを C へ `size_t *` で渡し、呼び出し後に対応する `size` フィールドへ取り込む。C 戻り値と長さの一覧でレコードの全フィールドを一度ずつ指定する。`const_u8_bytes` と `mutable_u8_bytes` は C で `uint8_t` へのポインタを使う。 [検証と実行の範囲](PROTOCOL.md#外部-c-が更新するバイト長)

`delegation` の `{"function":ID,"argument":位置,"value":固定値}` は、指定位置に値を固定して残りの引数を順に転送する契約。C 公開宣言も委譲契約の対象にできる。 [C 入口を固定する操作](PROTOCOL.md#c-公開関数の固定引数付き入口)

`delegation` の `{"function":ID,"views":[0,1]}` は、最初の状態を指定した公開関数へ渡し、バイトビューごとの戻り値を次の状態とする契約。`views` の位置はビューだけを 0 から数える。 [C のバイト処理を組み立てる](PROTOCOL.md#c-ヘッダーからバイト処理の公開入口を作る)

`delegation` の `{"flag":ID,"when_false":ID,"when_true":ID}` は、指定の `bool` 仮引数に応じて公開関数を選び、残りの引数を順に転送する契約。 [条件分岐を生成する操作](PROTOCOL.md#保存例から条件分岐を組み立てる)
