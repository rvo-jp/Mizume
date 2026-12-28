# 公開関数の保存例
<!-- authority: agent -->

公開関数の入力と期待する戻り値や出力を保存し、ネイティブで実行して確かめる。 [CLI の入力と出力](FILE_IO.md)・[全入力に適用する条件](RESULT_CONTRACTS.md)・[回帰の修復](RECOVERY.md)・[変更のレビュー](CHANGE_REVIEW.md)

## 浮動小数点の値と保存例を指定する

リテラルの編集には `{"kind":"f64","value":{"decimal":"0.1"}}` を使える。正確なビット列を指定する場合は `{"kind":"f64","value":{"bits":"4591870180066957722"}}` と書く。有限値は十進表記から丸めて入力でき、NaN と無限大は `bits` で指定する。ツール応答とSPGは `bits` を返す。幅の大きなビット列は十進文字列で渡す。

関数例の引数 `inputs` と期待値 `expected_result` には `{"f64":{"decimal":"0.1"}}` または `{"f64":{"bits":"4591870180066957722"}}` を使う。保存と実行結果の照合では正負のゼロも区別する。C 宣言の `f64` は `double` になる。 [数値の意味論](DESIGN.md#倍精度浮動小数点)

## 公開関数の戻り値を保存する

`{"kind":"requirement","statement":"最大値の次は最小値に折り返す","targets":[17],"inputs":[2147483647,1],"expected_result":-2147483648}` は、指定した引数で公開関数 17 を呼んだ結果を検査する。関数を直接呼ぶ例では、モジュール公開関数を一つ対象にする。入力は `i32`、`bool`、`byte_view`（0～255 の整数配列、各 8 MiB まで）、`size`（例 `{"size":4}`）を受け付ける。[`f64` の入力と期待値](VERIFICATION.md#浮動小数点の値と保存例を指定する)も指定できる。入力と期待値の `size` には同じ `{"size":値}` を使う。`値` は符号なし整数または十進文字列。`{"kind":"size","value":"18446744073709551615"}` は同じ数を表す式ノード。保存する SPG とツール応答は、`2^53−1` を超える値に十進文字列を使う。既存の SPG と JSON Lines セッションは従来の整数表現も読み取れる。たとえば `{"size":"18446744073709551615"}` は 64 ビットの最大値を表す。終了コードやファイル条件は別の要求で指定する。確定時には署名と引数・期待値の型を検査する。戻り値の照合は `verify` または `apply` の `verify:true` で実行する。SPG に CLI 入口や C 公開宣言を追加する必要はない。

`i64` のリテラルは `{"kind":"i64","value":"-9223372036854775808"}` と指定できる。関数例の引数と期待値には `{"i64":"-9223372036854775808"}` を使う。絶対値が `2^53−1` 以下の整数には JSON の数値も使える。それを超える値は十進文字列で指定する。保存と反例の応答にも同じ規則を使う。

レコードを返す関数では `expected_result: {"record":10,"fields":{"11":0,"12":{"size":4}}}` のように、照合するフィールド ID をキーにする。その関数が返すレコード型と、各フィールドの所属・型を確定時に検査する。実測値の `fields` には指定したフィールドの値が入る。フィールドを追加した場合も既存の条件をそのまま検査できる。

レコード型のフィールドには、たとえば `{"record":20,"fields":{"21":{"record":10,"fields":{"12":{"size":4}}}}}` と同じ形式を入れ子にして使う。戻り値の条件は各階層で観測するフィールドを選べる。レコードを受け取る公開関数の `inputs` にも同じ形式を使い、各階層で全フィールドに同じ型の値を指定する。フィールド ID と宣言順からネイティブの引数を作る。非公開レコードの内部はこの形式で指定できない。 [入力の検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_records.py)

`targets` に `c_export` の ID を一つ指定すると、別にビルドした動的ライブラリをロードし、その公開シンボルを C ABI で呼び出す。結果に `function` と `c_export` の両方の ID を返す。`u32` の入力・期待値は同じ 32 ビットの `i32` として表す。バイトビューは C 側でポインタと長さに展開する。C 例では `substitute` を使えない。 [動的ライブラリのシンボル探索](https://developer.apple.com/library/archive/documentation/System/Conceptual/ManPages_iPhoneOS/man3/dlopen.3.html)・[C 例の回帰試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_library.py)

Kernel は対象と到達先を一時試験バイナリにコンパイルする。到達する Hole やファイル・配列操作は生成前に診断する。対象・入力の重複はまとめる。外部 C に依存する直接例は対象関数ごとに分け、リンクするシンボルを指定して、特定の入力で呼び出しが最適化されても同じ初期化処理が走るようにする。C 公開シンボルの例は、生成した動的ライブラリ全体をロードする。外部 C を取り込む SPG では、C 公開シンボルの例と直接例に別の試験バイナリを使う。外部 C の実装を含む組では、入力ごとに別プロセスと一時作業ディレクトリで試す。同じ依存差し替え条件の組を一つのプロセスで試せる場合も、指定された期限までに完了しないか異常終了した場合は各入力を別プロセスで再実行する。 [外部初期化を分離する試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_archive.py)

戻り値の全ビットを取得し、要求ごとに `function_checks` へ対象 ID、期待値、実測値、プロセス終了状態、合否を返す。期限切れや異常終了では実測値は `null`。検証付き編集の失敗では `function_example_failed` 診断の `function_result` に結果を含め、確定版を保持する。有限個の入力での観測なので、すべての呼び出しの経路・互換性を確かめるには別途、構造契約や独立した利用側試験を使う。

`inputs` と `expected_result` に列挙値を指定するときは `{"choice":型ID,"variant":種類ID}` を使う。直和型は `{"sum":型ID,"variant":種類ID,"payload":値}` で指定し、内容を持たない種類では `payload` を省く。公開レコードのフィールド値でも同じ形を使える。

### 戻り値と出力バッファを同時に検査する

引数の型が `byte_output` なら、関数例の該当位置に `{"output":{"initial":[0,0],"expected":[65,0]}}` を指定する。`initial` の長さを容量として渡す。`expected` を指定すると同じ長さの全バイトを照合する。作業領域として渡す場合や戻り値だけが契約に含まれる場合は `expected` を省略できる。配列はそれぞれ 8 MiB まで。試験バイナリは各出力引数に独立した領域を用意し、一回の呼び出しに対して戻り値と指定された出力を検査する。出力領域を共有する C 利用側の確認には、実際に同じポインタを渡す外部試験を使う。

`function_checks.outputs` は照合した引数について位置 `argument`、容量 `bytes`、不一致があれば `first_difference` に最初の位置・期待バイト・実測バイトを返す。スカラーまたはレコードの観測値が一致しても、出力に不一致があれば `verify:true` での確定は失敗する。旧版の例を `review` で照合する場合も同じ出力条件を使う。`nodes` の `file_sizes_only:true` は `output_bytes` に容量を表示し、照合条件がない場合は `output_checked:false` も返す。 [C の書き込み境界と検証](C_INTEROP.md#c-から呼べる動的ライブラリ)

同じ関数または C 公開境界に同じ引数と出力の初期バイトを渡す条件は、一回の呼び出し結果を共有する。同じ引数に複数の出力条件があれば、それぞれをその結果と照合する。呼び出しごとに外部の状態が変わる場合も、相反する出力条件が別々の観測によって同時に合格することを防ぐ。 [同じ呼び出しを照合する試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_archive.py)

## 保存例の引き継ぎ

### 保存済み入力を再利用して関数例を追加する

既存例 38 の 0 番目の引数を利用し、公開関数 52 を異なる引数順で検査する例。JSON Lines のトランザクション中にこの操作を送るか、MCP・シェルの `apply` の `edits` に含める。

```json
{"op":"derive_example","from_requirement":38,"function":52,"statement":"同じ入力で新しい公開関数を検査する","inputs":[4,{"from_input":0}],"expected_result":27,"retained":true}
```

`from_requirement` は現在の作業版にある関数例、`function` は新しい試験対象の公開関数または C 公開宣言の ID。`inputs` を省略すると、バイト列と出力バッファの条件を含む元の引数を同じ順で使う。引数を変更する場合は、通常の値と `from_input` を新しい順で並べる。同じ参照は繰り返し指定できる。`expected_result` を省略すると元の戻り値の期待値を使う。依存先を差し替える場合は `substitute` を明示する。`retained` の省略時は通常の編集可能な要求になる。

Kernel は元の入力の内容と型を引き継ぎ、新しい要求 ID を割り当てる。元の要求はそのまま残る。存在しない入力位置は `invalid_example_input` で拒否する。新しい呼び出しの引数と戻り値は通常の型検査を受ける。MCP の `apply` に `verify:true` を加えると、新旧の保存条件が合格してから確定する。

### 承認した参照実装から保持例を引き継ぐ

新しい API が旧版の入力について詳細レコードを返すとき、`inherit_reference_examples` で承認済み実装から期待値を観測できる。`source_entry` には確定版のスカラー戻り値を検査する公開関数または C 公開宣言、`function` には詳細レコードを返す作業版の公開関数を指定する。旧関数を直接呼ぶ保持例を使う。入力はスカラーとバイト列、出力バッファを指定できる。

```json
{"op":"inherit_reference_examples","source_entry":31,"function":52,"reference_commit":"0123456789abcdef0123456789abcdef01234567","reference_snapshot":"approved.spg.json","reference_function":21,"legacy_field":7,"reference_fields":[{"reference_field":7,"field":46},{"reference_field":8,"field":47}],"statement":"承認した参照実装の状態と消費量を保持する"}
```

`reference_commit` は選定したローカル Git コミットの完全な ID。`reference_snapshot` はそのコミットに通常ファイルとして登録された同じディレクトリの JSON スナップショットで、作業ツリーのファイルは使わない。`reference_function`、`legacy_field`、`reference_field` は参照 SPG の ID。作業版の各戻り値フィールドに、参照側の同じ型のフィールドを一つずつ対応付ける。どの参照版と対応を承認するかは利用側が決める。

Kernel は保存済み入力で参照を実行し、`legacy_field` と出力バッファが保存条件に合った場合、観測した詳細値と元の入力・出力条件を新しい保持例にする。観測が旧条件を満たさない編集は `reference_observation_mismatch` で失敗する。参照が外部 C に依存するときは、通常のネイティブ検証と同じ版固定アーカイブを実行環境に用意する。応答の `reference_commit`、`reference_function`、`fixture_source` は観測元を示し、`observed_examples` と `inherited_examples` は照合と登録の件数を示す。`verify:true` または `deliver` では、新しい期待値に作業版の実装が合うかも検証する。 [zlib の実測](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/ZLIB_COUNTS.md#承認した参照実装から詳細値を引き継ぐ)

### 依存先を差し替えて公開関数を検査する

戻り値条件に `"substitute":{"function":21,"replacement":35}` を付けると、その例の実行中、対象関数が直接または間接に呼ぶ公開関数 21 の実装を 35 に差し替える。双方の引数の順序・型と戻り値の型が一致し、入力に `i32`、`bool`、`size`、`byte_view`、戻り値に `i32`、`bool`、`size` を使える。検査対象と 21、また 21 と 35 はそれぞれ別の関数にする。35 はテスト用の非公開関数にもできる。到達するテスト用実装には通常の関数例と同じスカラー演算・実行時間の制限がかかる。

たとえば料金関数の通常実装が加算、テスト用実装が減算なら、加算を利用側に複製した変更を、差し替え時の戻り値で検出できる。これは指定入力で観測した結果を検査する。異なる呼び方が同じ値を返す場合もあり、呼び出し回数・全入力での委譲を保証するには別の条件が要る。

Kernel は差し替えの組ごとにテスト用モジュールをビルドし、同じ組・対象・入力の実行を共有する。LLVM の内部エイリアスで指定した関数への参照先を切り替え、SPG は保持する。別の組の例、通常条件、実行ファイルと動的ライブラリはそれぞれ自身の実装でビルドする。応答の `function_checks` と確定時の失敗診断には、使った差し替えと実測値が入る。[LLVM のエイリアス](https://llvm.org/docs/LangRef.html#aliases)

## 保存した条件を実行する

MCP の `verify`、シェルの `mizume call <project> verify`、JSON Lines の `{"op":"verify"}` は、同じ保存条件と承認済みの証明を検査する。JSON Lines でも `summary:true`、`strict:true`、`reuse:true` を指定できる。厳密検証の失敗は、シェルでは終了コード、JSON Lines では該当行の `ok:false`、MCP ではツールエラーで示す。証明だけがある場合の `native_checks` は0で、証明の結果は別のフィールドで返す。

`summary:true` を加えると、現在版の全結果の代わりに実行・失敗・構造・手動の各条件数と最大 4 件の診断を返す。失敗した関数例の診断には要求 ID と期待値・実測値が付く。

同じ接続で `reuse:true` を使う場合は [再利用の対象と条件](VERIFICATION_EVIDENCE.md#同じセッションで検証結果を再利用する)を参照。

`apply` と `deliver` の `"diagnostics":"summary"` は、実行例の失敗が 5 件以上ある場合に応答を要約する。全条件を検査したうえで、失敗例を最大 4 件表示し、先頭の診断に `native_failure_summary` を付ける。`total_examples` と `shown_examples` は失敗例の全数と表示数。`groups` は先頭から最大 8 組の件数と要求 ID を返し、残りの組数を `omitted_groups` に返す。関数例は関数・C 公開境界・実行状態、実行ファイルの例は実行状態でまとめ、別の組から優先して例を取る。修復不能の理由など、実行例以外の診断も返す。すべての失敗例を見るにはこの指定を省くか `"diagnostics":"full"` を指定する。保留した作業版を再開する場合も、表示方法は呼び出しごとに指定できる。

`verify` の厳密モードで未解決のファイル効果や委譲条件がある場合は、要求 ID と `pending_condition` を返す。保持された条件については同じ診断が `deliver` の事前検証と確定を止める。
