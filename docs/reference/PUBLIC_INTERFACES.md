# 公開インターフェースを照会する
<!-- authority: agent -->

公開した関数、C の入口、実行入口を、実装のノードを取得せずに調べる。保存例で既存の C 入口を選び、検証を経て別名を追加する操作も扱う。要求は CLI と MCP で共通。 [呼び出しと応答](AGENT_TOOLS.md)

## 署名と宣言済みの契約

公開関数を調べるときは `overview` に `view:"public_api"` と関数名またはモジュール名・ID を指定する。モジュールの公開関数について、現在のリビジョン、モジュール名と ID、関数の署名と ID、関数を単独で直接指定した要求を返す。必要なら `include_file_effects:true` や `include_file_paths:true` を加える。読み書きで対象を探す場合は `file_effect` で絞れる。実装は ID を指定した `nodes` で取得できる。

```sh
mizume call project.spg.json overview '{"view":"public_api","names":["normalize"]}'
```

閲覧中の公開関数にモジュール単位の事後条件が適用される場合、ページの `module_postconditions` に該当件数と最大4件の `id`、`module` を返す。宣言の詳細は要求 ID で照会できる。各版での適用と検証の規則は [モジュールの事後条件](RESULT_CONTRACTS.md#承認した出力条件を確定に使う) に示す。

閲覧中の公開関数または所属モジュールにファイルの許可条件がある場合、宣言済みの条件をページ全体で一度 `file_contracts` に返す。要求 ID、保持状態、該当する `selected_targets`、許可する作用と引数を確認できる。`count` は該当する要求の全件数。本文は保持されたものを先に最大4件。各行で、このページに関係する許可の `permission_count` を数え、最大8件を表示する。すべての許可や適用対象が必要な場合は要求 ID を `nodes` で読む。 `when` がある行は、指定した真偽値の引数に適用される宣言を示す。

次はバイト入出力の公開関数をモジュール名で調べたときの応答。宣言された条件があれば実装を読まずに引数の役割を特定できる。同じ署名を持つ別の関数でも、関連付いた条件まで取得できる。 `include_file_effects:true` を加えると現在到達する作用や外部呼び出し・Hole の情報が関数ごとに入る。保存契約の現行リビジョンでの検査結果は `verify` の `structural` と `pending_file_effects` を確認する。

```json
{"file_contracts":{"count":1,"items":[{"allowed_file_effects":[{"argument":0,"effect":"read"},{"argument":1,"effect":"write"}],"id":11,"permission_count":2,"retained":true,"selected_targets":[10]}]},"functions":[{"id":9,"module":{"id":10,"name":"amber"},"name":"operate","parameters":[{"name":"path0","type":"path"},{"name":"path1","type":"path"}],"requirements":[],"returns":"i32"}],"next_after":null,"revision":1}
```

C の利用側から調べる場合は `view:"public_c_api"` を使う。`names` は C シンボル名で照合し、`module` は実装関数が属するモジュールを選ぶ。`exports` に C 宣言、対応する関数 ID、C 公開宣言を直接指定した要求が入る。同じ関数を別名で公開していても、別名への要求は各 C 公開宣言で個別に表示する。

`requirements` の各行には根拠の種類 `evidence` が付く。`saved_example` は保存した実行例、`saved_condition` は結果互換性や呼び出し制約などの保存条件、`statement` は記述した要求。照会自体は例や条件を実行しない。同じ文と保持状態を持つ実行例は代表 ID と `occurrences` にまとめる。各関数は最大4行で、保存条件を先に表示し、その中でも保持された要求を優先する。複数の対象に結び付いた要求がある場合は、`shared_requirements` に最大4件の ID を返す。追加の行や ID がある場合は `requirements_omitted:true` を返し、長い文やページの文量上限を超える文には `statement_omitted:true` を返す。詳細は `nodes` に要求 ID、全参照元は関数 ID を `incoming_to` に指定する。`requirements` の空配列は、その入口だけを対象とする要求が登録されていないことを示す。

## 保存例から候補を選ぶ

指定した入力・結果の組が保存されている入口を探す場合は、API 照会に `case:{"inputs":[1],"expected_result":84}` を加える。入力と期待値はいずれも `i32`・`bool`・`size` のリテラル。要求一覧の代わりに `saved_example` を返す。同じ型付き入力を持つ直接例が一致すれば `matches`、異なれば `differs`、両方あれば `conflicting`、なければ `unrecorded`。署名と入力・結果の型が合わない入口には `incompatible` を返す。該当する例の ID を取得できる。関数を差し替える試験は対象外。保存済み期待値の照会なので、実測や未登録入力への一般化には別の検証が要る。

保存例を既に特定できるなら、`case:{"from_requirement":42}` でその入力と期待値を使える。対象 ID は直接呼び出しの戻り値を検査する保存例。バイト列は Kernel 内で比較し、要求にも応答にも中身を含めない。書き込み用バッファは初期バイト列を入力として照合し、保存例が期待する書き込み結果を戻り値と併せて比較する。レコードの戻り値では保存例に列挙されたフィールドを照合する。どれか一つで違いが分かれば `differs` の根拠になり、すべてを確認する例があれば `matches` の根拠になる。両方の例があれば `conflicting`、根拠が不足すれば `unrecorded` を返す。関数の差し替えとパス入力は対象外。

同じ入力で別の戻り値を探す場合は `case:{"from_requirement":42,"expected_result":7}` のように指定する。戻り値は保存例と同じ型を使う。入力と保存された出力バッファの期待値は照会に引き継ぐ。

複数の入力を同時に指定する場合は `case:{"all_of":[{"from_requirement":42},{"from_requirement":61}]}` を使う。同じ型の署名で入力が異なる例を2件から8件指定する。同じ呼び出しの戻り値や書き込み条件は一つの保存例に含める。保存例の矛盾を優先して返し、いずれかの入力で結果の違いが確定すればその入口を除外する。すべての条件に根拠がある入口は `matches` と根拠の `ids` を返す。違い、矛盾、記録不足の判断に使った入力は0始まりの `case_index` で示す。`alias_c_export` にも同じ条件を渡せる。成功時の `examples` に一致の根拠を入力順で返す。

利用する入口を選ぶだけなら、API 照会に `case_decision:true` を加える。指定範囲の全入口を照合する。`coverage` に結果別の件数を返し、一意なら `status:"unique"` と、その入口の署名・ID・根拠を `entry` に返す。記録不足や矛盾では判断を止めた入口、複数一致では根拠のある二入口の ID を返す。`no_match` の場合、`coverage` で既知の違いと型の不一致を区別できる。ページ範囲を指定する `after` とは別の照会で、明示した `names` が選択範囲に存在するかも検査する。

記録不足の入口を実行して調べる場合は `verify` に `api_case:{"target":32,"revision":4,"case":{"from_requirement":42}}` を単独で渡す。`target` は一つの公開関数か C 公開宣言の ID。リビジョンを省略すると現在の確定版を使う。ネイティブに実行できれば `status:"checked"` と、入力ごとの `matches` または `differs` を返す。違いがあれば、スカラーの実測値や最初に違った出力バイトを確認できる。ファイル操作、外部呼び出し、Hole に到達する場合は `blocked_effects` とその根拠、実行が完了しなければ `inconclusive` を返す。観測は一時的で、確定版と保存例の内容は実行前のまま維持する。

承認した観測を保存するには `apply` の `derive_example` に入力元の要求 ID と対象を指定する。`inputs` を省略すれば全引数を再利用できる。戻り値の期待値を変える場合だけ `expected_result` を指定する。 [保存例を再利用する操作](VERIFICATION.md#保存済み入力を再利用して関数例を追加する)・[承認済みの参照から一括登録する](VERIFICATION.md#承認した参照実装から保持例を引き継ぐ)

## 実行入口の公開引数と作用を取得する

`overview {"view":"entry_contract","include_file_paths":true,"include_snapshot_sha256":true}` は、ネイティブ実行入口とその公開インターフェースを返す。`positionals` は外部から渡す順で、その位置に結び付く仮引数 ID、名前、型を含む。`option` に名前付きオプションの仮引数 ID、名前、受理するラベル、省略時のラベルを返す。省略を許さない場合の `default` と、オプションがない場合の `option` は `null`。実行入口を選んでいなければ `entry:null` を返す。

同じ SPG の仮引数を維持する改訂では、仮引数 ID と `positionals` から起動時の順を求められる。ID が再割り当てされる取り込みや統合をまたぐ場合は対応付けを確認する。`include_file_paths:true` は到達し得る読取り・書込みと、その由来の仮引数 ID を返す。由来が確定しないときは `parameter:null`、返した由来が全件より少ないときは `count` が配列長を超える。作用の照会が表すのは実行前に構造から分かる可能性。必要な場合は `revision` と `snapshot_sha256` を `build` へ渡し、照会した版から成果物を生成する。 [実行入口の意味論](FILE_IO.md#ヘルプと名前付きオプションを持つ実行入口)

出力候補の検査を指定した入口は `publication_verification` に、発行先の仮引数ID `destination`、検査関数ID `function`、検査に渡す入口仮引数のIDの配列 `arguments` を返す。直和型の戻り値から観測を渡す場合は、その成功種類のIDを `success_variant` に返す。借用した候補を検査する入口は `candidate_type:"artifact_view"` を含む。CLIだけが受け取る宛先のIDは、戻り値を発行する場合は `returned_output`、畳み込みで候補を作る場合は `streamed_output` に返す。この書込みは実行ファイルの発行処理が行い、`entry_contract` の効果に含まれる。 [保存する作用条件の適用範囲](FILE_POLICY.md#ファイル効果を照会して保存条件にする) `output_stdout_on_dash:true` の入口は、発行先の一文字の `-` を標準出力として使える。検査関数が使う作用はその関数IDから確認できる。 [候補の検査](FILE_PUBLICATION.md#検査してから候補を発行する)・[戻り値の発行](FILE_PUBLICATION.md#戻り値のバイト列を発行する)

モードごとの作用を調べるときは `option_value` に名前付きオプションのラベル、真偽値、または `{"variant":26}` を指定する。`effect_scope.option_value` がその版のラベル、`effect_scope.argument` が仮引数に保存できる値。後の版にも同じ `argument` を指定すると、ラベルの改訂を追従できる。

真偽値のモードが選ぶ入口が仮引数をそのまま渡す直接呼び出しなら、選択先の作用を公開仮引数に対応付け、`effect_scope.scope` に `selected_call` を返す。前処理や外部呼び出しがある場合など、絞り込む根拠が不足すれば全モードの可能性を `whole_entry` として返す。`include_file_paths:true` はこの範囲のパス由来を付ける。名前付きオプションに属さない値は `unknown_cli_option_value`。`-` による標準入出力への切替や成果の生成は実行条件で照合する。

## 型とファイル作用で呼び出し先を探す

利用側が許せるファイル作用を決めている場合は、`for_call` を `view:"public_api"` と名前またはモジュールに加える。署名に条件があるときは `parameters` と `returns` を指定する。型が要件に含まれなければ省略でき、省略した型は選ばれた候補に表示する。次の照会では、署名を事前に取得せず、引数0からの読み取りと引数1への書き込みを許す保持契約を使える入口を探す。指定する位置は0始まりで、`path` 引数に限る。共有する引数の役割が分かっていれば、`argument` の代わりにその `role` ID で探せる。公開署名には、仮引数に結び付く `role` ID が表示される。

```sh
mizume call project.spg.json overview '{"view":"public_api","module":"processing","for_call":{"require_retained":true,"allowed_file_effects":[{"effect":"read","argument":0},{"effect":"write","argument":1}]}}'
```

入力の真偽値が決まっている呼び出しは、`for_call.when` に `{"role":71,"equals":false}` または `{"argument":2,"equals":false}` を並べて指定する。候補の仮引数に対応付け、すべての値を前提に作用を調べる。指定できる条件は最大16件。真偽値でない役割や、明示した型一覧に合わない位置を指定すると照会は `invalid_call_policy` を返す。候補ごとに真偽値引数が見つからない場合や、同じ仮引数に相反する値が対応した場合は、署名の不一致に数える。`require_retained:true` の場合は無条件の保持契約か、指定した条件の一つと、引数位置または役割 ID、その値がすべて同じ保持契約を照合する。条件付きの根拠は `file_policy_evidence.when` でも確認できる。

全候補を一度に評価し、`coverage` に適合・署名の不一致・許可外の作用・未確認の件数を返す。一意なら `status:"unique"` と `entry`、複数の適合なら `ambiguous` と最大4件を返す。未確認候補があり適合が一意に確定しない場合は `unknown` と根拠を返す。候補が全件不適合なら `no_match` と、ファイル作用で除外した候補の根拠を最大4件返す。由来が引数なら、許可範囲から外れた引数の位置 `argument` も表示する。長い関数名は省略し、ID で照会できる。

後続リビジョンでも同じ上限を守る必要があれば、`for_call` に `require_retained:true` を加える。Kernel は現在の実装を照合し、同じ制約か、より狭い許可を持つ保持契約が一つあり、現行の全対象を検証できる候補を選ぶ。

成功時の `entry.file_contract` は根拠の要求 ID。`entry.module_name` でモジュール名を取得できる。適合・未確認候補の `file_policy_evidence` は、契約がその候補を覆う `target` と宣言済みの許可を最大8件返す。`permission_count` は宣言した許可の総数で、省略された許可は要求 ID から取得できる。未確認の理由に含まれる `pending.target` は、同じ契約の検証が残る入口であり、適用対象のモジュール ID と区別する。

該当する保持契約が見つからない候補は `coverage.missing_retained_file_policy` に数え、該当しても確認できない契約は `unknown` と理由を返す。複数の異なる保持契約の組み合わせによる証明はこの照会の範囲外。

保持契約の照合では、引数位置で指定した許可は同じ位置に、役割で指定した許可は同じ役割 ID に照合する。保持契約がその作用を禁止している場合も、利用側の許可内に収まる。

`allowed_file_effects:[]` は読み取りと書き込みの両方を許さない。`"read"`、`"write"` はその種類を任意のパスで許す。指定した条件の型と許可範囲を調べる照会で、実際に渡される値、実行結果、パス同士の実ファイルの同一性は別に確認する。解析は現行の確定リビジョンに対して行い、今後も守る条件は保持要求に保存する。外部 C 呼び出し・Hole・パスの由来が不明な場合に、候補を保証済みとして扱わない。現在は Mizume の公開関数が対象で、`case` やページ送りとは個別に使う。 [判定の実測](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/API_PRESENTATION.md#型とファイル作用をもとに公開入口を絞る)

## 保存例で C の別名を選んで確定する

```sh
mizume call sqlite.spg.json alias_c_export '{"module":"SQLite","symbol":"prepare_for_job","case":{"inputs":[1],"expected_result":84}}'
```

`module` は候補を公開するモジュールの名前または ID。`names` で候補シンボルを限定できる。既知の保存入力を使うなら `case:{"from_requirement":42}` を指定する。型の合う候補のうち一つに一致し、他の候補がすべて記録上それと異なる場合、既存の C 宣言から別名を作る。元の宣言と関数を維持する。`inherit_examples:true` を指定すると選んだ入口の保持例も別名へ複製する。

確定前に保存済み条件を実行し、選定の根拠になった例を新しい C シンボルからも実行する。新しい入口での試験には同じ候補ライブラリと、保存済み入力・期待値を使う。`verified_alias_examples_count` は新しい入口で合格した例の数。保持例を追加するかどうかは `inherit_examples` の指定に従う。差分が同じ C 宣言の別名と指定時の保持例追加だけであることも検査する。成功応答は `status:"applied"`、確定リビジョン、新しい宣言と選択元の ID、照合に使った例の ID、検証済みの保存条件数を返す。`verified_change` は保持した既存ノード数、実行入口の保持、同じ関数と C 宣言を共有すること、追加した保持例数を示す。`ambiguous`、`unrecorded`、`conflicting`、`no_match` は保留。`revision` を省略すれば現在の確定版を使う。先に照会した版に限定するならそのリビジョンを送る。検査に失敗した場合は確定版を維持して診断を返す。

`alias_c_export` の既定は `diagnostics:"summary"`。ネイティブ試験に5件以上失敗すると、失敗件数、影響を受けた入口ごとの件数、最大4件の代表例を返す。詳細が必要なら `diagnostics:"full"` を指定する。 [失敗の要約フィールド](VERIFICATION.md#保存した条件を実行する)
