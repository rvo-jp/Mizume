# CLI・MCP のエージェント向け操作
<!-- authority: agent -->

`mizume call` と MCP の要求、応答、失敗時の扱い。設定と作業の流れは [既存エージェントとの接続](../guide/AGENT_INTEGRATION.md)を参照。

## 単発の CLI 呼び出し

`mizume call <project.spg.json> <tool> <json|->` で操作を一回実行する。最後の引数は JSON オブジェクト、または標準入力から 1 オブジェクトを読む `-`。`apply` の本文は MCP と同じ `revision` と `edits` を含む。1 回ごとに Kernel がプロジェクトを開き、終了するとロックを解放する。成功時は終了 0、操作失敗時は標準出力に `diagnostics` を返して終了 1。確定後に発行先で衝突する `deliver` の結果は MCP と同様に `artifact.status` で確認する。

標準出力に応答を書けない場合は、標準エラーに `Mizume response I/O failed` を出して終了 1 になる。操作がすでに確定している場合もあるため、再送する前に `overview` で現行のリビジョンと変更対象を確認する。

## MCP の初期化

MCP の `initialize` 応答の `instructions` に、接続時点の `revision` と最初の挿入に割り当てる `next_id` が入る。変更の対象と意味が既知なら、その値で最初の編集を送れる。接続中に確定した後は確定応答の新しいリビジョンを使う。クライアントが初期案内をモデルに渡さない場合や、対象の確認が必要な場合は `overview` で取得できる。 [MCP の初期応答仕様](https://modelcontextprotocol.io/specification/2025-11-25/schema#initializeresult)

## MCP ツール

| ツール | 用途 |
| --- | --- |
| `overview` | リビジョン、入口、次の割当 ID、モジュール・トップレベル関数・要求の一覧を取得する。`module` にモジュール ID を指定すると所属関数を返す。`names` に関数名を最大 32 個指定すると、完全一致する関数だけを返す。 |
| `nodes` | ID で指定したノードを最大 32 件読み取る。`subtree`・`subtrees` は関数やブロックの包含ノードを取得する。大きな関数は `subtree_limit` で一度に取得する件数を増やせる。`incoming_to` は包含元、呼び出し元、変数参照元、要求リンクを取得する。 |
| `describe` | `{}` でノード一覧、`{"edit":"complete_integer_holes"}` で編集一件、`{"kind":"i32"}` でノード一種、`{"tool":"apply"}` でツールの入力スキーマ、`detail:"full"` で完全版を取得する。 `field` で [編集やノードの一項目](#ノードと編集の項目を調べる)を選べる。ノードの意味は [SPG ノード](NODES.md) を参照。 |
| `alias_c_export` | 指定した保存例に一意に合う C 公開入口を選び、同じ関数・宣言で別名を追加する。保存条件を実行してから確定し、他候補の結果が不明または複数の一致があれば保留する。 |
| `inspect_c_header` | 外部 C ヘッダーの指定した関数から型を取得する。バイト長や資源との対応を決めたら、`import_c_header` 編集で型と引数順を生成・照合できる。同じ編集の `wrapper` で型付きの公開関数も作れる。 [指定方法](C_INTEROP.md#外部の-c-ヘッダーから宣言を作る) |
| `apply` | 基準リビジョンに対して最大 256 件の編集を一度に検証・確定する。同じ MCP 接続内で失敗した作業版を保持し、修正分だけ送って再開できる。C ABI の固定引数付き入口は既存シンボルから一操作で生成できる。 [失敗した編集の再開](#失敗した編集の再開)・[C ABI の指定形式](C_INTEROP.md#c-公開関数の固定引数付き入口) |
| `build` | 確定版をプロジェクトディレクトリ内の新しいファイル名にビルドする。C 公開宣言を持つ SPG からは動的ライブラリ（`dylib`）、静的アーカイブ（`static_archive`）、`object`、`c_header` を生成できる。外部 C 関数の実装を照合するヘッダーは `c_import_header`。 [C 宣言からのヘッダー生成](C_INTEROP.md#c-および-c-向けヘッダーを生成する) |
| `verify` | 保存済みの自動受け入れ条件を確定版で実行する。`summary:true` で条件数と最大 4 件の診断を返す。`strict:true` は保存検査の失敗や未確認をツールのエラーとして返し、CLI では非ゼロで終了する。詳細照会の `checks` は実行入口、`function_checks` は公開関数、`structural` は保存した構造条件の検証結果。一意な修復候補があれば次の操作を `suggested_call` で取得できる。 [修復の適用条件](VERIFICATION.md#一意な修正の検証付き適用) |
| `review` | 基準スナップショットと確定版を比べ、変更・影響を受ける要求と公開境界、静的検査で残った課題を取得する。 [変更範囲と検証状況](VERIFICATION.md#変更範囲と検証状況を確認する) |
| `deliver` | 最後の一括編集を検証して確定し、検証済みの成果物を発行する。 [成果物の種別と発行条件](DELIVERY.md#通常の発行と再試行) |
| `recover` | Git HEAD と一致する SPG で公開関数や C 宣言の保持例、または直接保持した戻り値の同値条件が失敗した場合に、一意な修復を検証して確定する。 [探索・確定条件](VERIFICATION.md#git-履歴から参照版を選んで回帰を直す) |

一覧は ID 昇順で、包含部分木は既定で最大 64 件、ルートや参照元は最大 20 件ずつ返す。先頭の照会では `after` を省略する。`next_after` が整数なら次の照会の `after` に渡し、`null` なら終了する。`after:null` には終端を示す診断を返す。複数回の問い合わせを合わせて扱うときは、応答の `revision` が一致することを確認する。

MCP の入力スキーマは、指定した成果物に必要なファイル名の接尾辞を示す。動的ライブラリは macOS で `.dylib`、Linux で `.so` または `.so.1.2` のような版付きの名前を使う。静的アーカイブは `.a`、オブジェクトは `.o`、C ヘッダーは `.h`。 `build` に `revision` を指定すると、接続の確定版がそのリビジョンに一致する場合に生成する。`overview` の `snapshot_sha256` も渡すと、同じ番号を持つ別の版を区別できる。発行した `.a` に付ける C ヘッダーを別の工程で生成する場合は、発行時の版を指定する。

`nodes` で要求の保存条件を調べるときは `file_sizes_only: true` を指定できる。ID 指定・部分木・参照元の本文すべてで、ファイル条件に `file_sizes.setup` と `file_sizes.expect` が付き、各ファイル名にバイト数が対応する。0 は空ファイル、期待値の `null` はファイルの不存在を表す。関数例で `byte_view` の入力を持つ位置には `{"byte_count":数値}` を返す。ほかの引数と戻り値の期待値は通常どおり取得できる。必要ならサイズ指定を外した `nodes` で内容を取得する。同じバイト列を新しい関数例に使う場合は、`apply` の [`derive_example`](VERIFICATION.md#保存済み入力を再利用して関数例を追加する) で要求 ID と 0 始まりの入力位置を指定できる。

承認した参照実装と旧入口の保持例がある場合は、`inherit_reference_examples` で新しい API の期待値を一括登録できる。入力や期待値を個別に取得する代わりに、確定済みの旧入口、参照コミットと関数、戻り値の対応を指定する。 [参照からの引き継ぎ](VERIFICATION.md#承認した参照実装から保持例を引き継ぐ)

`subtrees` に `{root, after?, max_depth?, matching?}` を最大 8 個指定すると、同じ確定リビジョンの部分木と、任意の `incoming_to` の参照元を一度に取得できる。各ルートの結果と `next_after` は指定順で返す。トップレベルの `after` は、同時に指定した参照元の続きに使う。既定では 64 件の枠をルート数で等分し、端数を切り捨てる。`subtree` または `subtrees` と併せて、ルート数から 128 までの `subtree_limit` を指定できる。明示した枠は、残りノードが少ない部分木から配分し、余った分を残りの部分木に回す。

`subtree` と併せて `max_depth` を指定するか、`subtrees` の各要素に `max_depth` を指定すると、その深さまでの包含ノードを取得する。ルートは深さ 0。関数を深さ 2 で取得すると、本体直下の宣言や分岐の ID が分かる。関係するブロックを別のルートとして掘り下げられる。値の範囲は 0 から 128。ページ送りでは同じルートと深さを指定する。

`matching` に `{"name":"digits"}` または `{"literal":9}` を指定すると、部分木から宣言名またはリテラルが完全一致するノードを取得する。リテラルは `i32` と真偽値に対応し、初期化式などへの参照 ID は照合対象から外れる。各結果の `parent` には部分木内で直近の包含親の `{id, node}` が付き、ルート自身の親は `null` になる。`max_depth` と組み合わせられ、ページ送りでは同じルート、深さ、照合条件を使う。

`incoming_kind:"requirement"` を加えると、要求からの参照に絞ってからページを区切る。`call` や `c_export` も指定できる。`binding` にはバッファの借用や切り詰めが含まれ、共有アーカイブへの参照などは `reference` で返る。一つの参照元から複数の辺がある場合は、専用の種類、包含、汎用の参照の順で優先する。続きの取得では同じ種類と `next_after` を指定する。

`incoming_to` と併せて `incoming_context: true` を指定すると、そのページの各参照元に `node` と `parent` が付く。`node` は参照元の SPG ノード、`parent` は直近の包含親の `{id, node}`。包含親のない参照元では `parent` は `null`。局所変数の読取りを含む比較式などを、参照元の ID から個別に再取得せずに確認できる。

API の使い方を調べる場合は `overview` に `view:"public_api"` と関数名またはモジュール名・ID を指定する。モジュールの公開関数について、現在のリビジョン、モジュール名と ID、関数の署名と ID、関数を単独で直接指定した要求を返す。必要なら `include_file_effects:true` や `include_file_paths:true` を加える。読み書きで対象を探す場合は `file_effect` で絞れる。実装は ID を指定した `nodes` で取得できる。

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

指定した入力・結果の組が保存されている入口を探す場合は、API 照会に `case:{"inputs":[1],"expected_result":84}` を加える。入力と期待値はいずれも `i32`・`bool`・`size` のリテラル。要求一覧の代わりに `saved_example` を返す。同じ型付き入力を持つ直接例が一致すれば `matches`、異なれば `differs`、両方あれば `conflicting`、なければ `unrecorded`。署名と入力・結果の型が合わない入口には `incompatible` を返す。該当する例の ID を取得できる。関数を差し替える試験は対象外。保存済み期待値の照会なので、実測や未登録入力への一般化には別の検証が要る。

保存例を既に特定できるなら、`case:{"from_requirement":42}` でその入力と期待値を使える。対象 ID は直接呼び出しの戻り値を検査する保存例。バイト列は Kernel 内で比較し、要求にも応答にも中身を含めない。書き込み用バッファは初期バイト列を入力として照合し、保存例が期待する書き込み結果を戻り値と併せて比較する。レコードの戻り値では保存例に列挙されたフィールドを照合する。どれか一つで違いが分かれば `differs` の根拠になり、すべてを確認する例があれば `matches` の根拠になる。両方の例があれば `conflicting`、根拠が不足すれば `unrecorded` を返す。関数の差し替えとパス入力は対象外。

同じ入力で別の戻り値を探す場合は `case:{"from_requirement":42,"expected_result":7}` のように指定する。戻り値は保存例と同じ型を使う。入力と保存された出力バッファの期待値は照会に引き継ぐ。

複数の入力を同時に指定する場合は `case:{"all_of":[{"from_requirement":42},{"from_requirement":61}]}` を使う。同じ型の署名で入力が異なる例を2件から8件指定する。同じ呼び出しの戻り値や書き込み条件は一つの保存例に含める。保存例の矛盾を優先して返し、いずれかの入力で結果の違いが確定すればその入口を除外する。すべての条件に根拠がある入口は `matches` と根拠の `ids` を返す。違い、矛盾、記録不足の判断に使った入力は0始まりの `case_index` で示す。`alias_c_export` にも同じ条件を渡せる。成功時の `examples` に一致の根拠を入力順で返す。

利用する入口を選ぶだけなら、API 照会に `case_decision:true` を加える。指定範囲の全入口を照合する。`coverage` に結果別の件数を返し、一意なら `status:"unique"` と、その入口の署名・ID・根拠を `entry` に返す。記録不足や矛盾では判断を止めた入口、複数一致では根拠のある二入口の ID を返す。`no_match` の場合、`coverage` で既知の違いと型の不一致を区別できる。ページ範囲を指定する `after` とは別の照会で、明示した `names` が選択範囲に存在するかも検査する。

記録不足の入口を実行して調べる場合は `verify` に `api_case:{"target":32,"revision":4,"case":{"from_requirement":42}}` を単独で渡す。`target` は一つの公開関数か C 公開宣言の ID。リビジョンを省略すると現在の確定版を使う。ネイティブに実行できれば `status:"checked"` と、入力ごとの `matches` または `differs` を返す。違いがあれば、スカラーの実測値や最初に違った出力バイトを確認できる。ファイル操作、外部呼び出し、Hole に到達する場合は `blocked_effects` とその根拠、実行が完了しなければ `inconclusive` を返す。観測は一時的で、確定版と保存例の内容は実行前のまま維持する。

承認した観測を保存するには `apply` の `derive_example` に入力元の要求 ID と対象を指定する。`inputs` を省略すれば全引数を再利用できる。戻り値の期待値を変える場合だけ `expected_result` を指定する。 [保存例を再利用する操作](VERIFICATION.md#保存済み入力を再利用して関数例を追加する)

`overview` に `include_nodes: true` を指定すると、現在のページのルートと包含子孫を ID ごとの `nodes` マップで一括取得できる。関数名やモジュールで絞り込むと表示された関数が起点になる。呼び出し先や要求から実装への参照はたどらない。マップの非整形 JSON が 12 KiB を超えると、ルート一覧に `nodes_omitted: "byte_limit"` を添える。残りのバイト数に収まる部分木があれば、`partial.roots` にそのルート ID を、`partial.nodes` に当該部分木の全ノードを返す。ページの ID 順に各ルートを試し、収まらない部分木を飛ばして後続を調べる。未収録の関数は名前で絞るか `nodes` の部分木照会で取得する。

`overview` に `include_node_guide: true` を指定すると、`node_guide` に `describe` と同じノードの型とフィールドの説明が付く。初めて扱う種類のノードを作る際に、リビジョンと説明を一度に取得できる。

`overview.names` はモジュールに所属する関数も返し、`module` と組み合わせるとそのモジュール内に限定する。所属関数の要約には `module` と `exported` が付く。本文を取得しない名前照会では、戻り値の型に加え、`parameters` に引数名と型を宣言順で返す。引数情報は 1 ページあたり合計 2 KiB 以内とし、収まらない関数では引数の件数を返す。詳細が必要なら、得られた関数 ID を使って `nodes` で対象を絞る。

`overview` に `{"view":"result_completion","module":"ledger"}` を指定すると、保存した制約で公開関数の結果 Hole を補完できるか分かる。`candidate` はリビジョンとスナップショットを固定した `candidate_call` を返す。その引数を `apply` に渡すと、補完した版の保存条件を検証して確定する。`blocked` は不足や不一致のある関数を返し、`next_after` で続きが取得できる。`no_result_holes` は公開関数の戻り式に直接の Hole がない状態。照会はソルバーやプログラムを起動せず、確定版を書き換えない。 [結果の補完](EDITING.md#固定した等式から戻り式を作る)

`apply` に `revision` と `edits` を送る。編集の形は JSON Lines のセッションと共通。[基本操作](SESSION.md#基本操作)のほか、[`extract_parameter`](EDITING.md#定数からの引数抽出)、[`introduce_variant`](EDITING.md#公開関数の互換性を保つ引数化)、[`repair_literal`](VERIFICATION.md#戻り値の失敗から整数定数の修正候補を求める)も指定できる。対象関数内で値が一意なら `literal:{"value":3}` のように指定できる。定数を引数化すると Kernel が型を決定し、対象の呼び出しを一括更新する。新しい引数と各呼び出しの従来値にも ID を割り当てる。通常の挿入ノードには、`overview` の `next_id` から順に ID が割り当てられる。同じ一括編集の中で、後から挿入するノードも参照できる。成功応答には新しいリビジョンと `inserted` の編集番号・割当 ID が返る。

既存のモジュールに公開関数を加える場合は `export_function` にモジュールと関数の ID を指定する。新規関数の挿入と一緒に適用でき、公開一覧を取得して組み直す作業は Kernel が引き受ける。 [指定と確定時の検査](EDITING.md#モジュールへ公開関数を加える)

既存公開関数を保ち、新しい引数付き API を公開する場合は `introduce_variant` で呼び出し元モジュールを指定する。 [互換性を保つ引数化](EDITING.md#公開関数の互換性を保つ引数化)

連続するスカラー引数を既存レコードのフィールドへ束ねる場合は `pack_parameters` を使う。旧署名を保ち、指定モジュールの呼び出しと保存済みの直接例をまとめて移行できる。 [引数をレコードにまとめる操作](EDITING.md#連続する引数をレコードにまとめる)

移行したモジュールが後続版で旧入口を直接使うことを制限する場合は、保持要求に `forbid_calls` を設定する。合意した例外は関数 ID で示す。 [旧入口の利用範囲](EDITING.md#モジュール内の旧関数の直接呼び出しを制限する)

旧入口の委譲契約が確定版にあれば、`enforce_call_scope` で制限違反を一括で修復できる。編集の再開でも、制限を保存する変更と同時にも使える。 [呼び出しによる違反の修復](EDITING.md#モジュール内の旧関数の直接呼び出しを制限する)

確定済みの旧入口の利用制限と引数伝播条件を調べて同じ編集で適用するには、`enforce_call_contracts` を使う。 [一括修復の条件と応答](EDITING.md#保持した呼び出し条件をまとめて修復する)

公開関数を残す移行は `introduce_variant` にモジュール名・関数名・定数値・呼び出し側モジュール名を指定できる。リビジョンが分かれば対象 ID の照会を省ける。 [指定例](EDITING.md#公開関数の互換性を保つ引数化)

ライブラリの API 変更では、対象名を `overview.names` で指定し、`apply.call_policy` で既存の全呼び出しに対する引数の定数条件を確定時に照合できる。 [指定形式と保証範囲](EDITING.md#呼び出し時の引数条件)

保持した要求は `overview.roots` の `retained: true` で探せる。初回に入口の Hole と要求を一緒に確定し、実装セッションではその入口を完成させる。意図的な仕様改訂には要求 ID を指定した `{"op":"set_requirement_retained","id":6,"retained":false}` を使う。 [保持と改訂の意味](DESIGN.md#編集と永続化)

`apply` に `verify: true` を加えると、作業版に保存した実行可能な受け入れ条件をすべてネイティブ実行で検証し、合格時に確定する。応答の `verified_requirements` は合格した要求 ID の一覧。条件が 0 件なら `no_executable_requirements`、不合格なら要求 ID 付きの `acceptance_failed` または `function_example_failed` を返す。同じセッションで直近の実行結果を再利用する場合は `reuse: true` を加える。関数例と実行ファイルの再利用件数を、それぞれ `reused_function_checks` と `reused_executable_checks` に返す。不合格の診断では `acceptance.expected_exit_code` と `acceptance.actual`（`exited` と実際のコード、`timed_out`、または `terminated`）を確認できる。ファイル条件の不一致があれば `acceptance.failed_files` に該当名が入る。手動確認の要求は実行件数に含まれない。

### 実行入口の公開引数と作用を取得する

`overview {"view":"entry_contract","include_file_paths":true,"include_snapshot_sha256":true}` は、ネイティブ実行入口とその公開インターフェースを返す。`positionals` は外部から渡す順で、その位置に結び付く仮引数 ID、名前、型を含む。`option` に名前付きオプションの仮引数 ID、名前、受理するラベル、省略時のラベルを返す。省略を許さない場合の `default` と、オプションがない場合の `option` は `null`。実行入口を選んでいなければ `entry:null` を返す。

同じ SPG の仮引数を維持する改訂では、仮引数 ID と `positionals` から起動時の順を求められる。ID が再割り当てされる取り込みや統合をまたぐ場合は対応付けを確認する。`include_file_paths:true` は到達し得る読取り・書込みと、その由来の仮引数 ID を返す。由来が確定しないときは `parameter:null`、返した由来が全件より少ないときは `count` が配列長を超える。作用の照会が表すのは実行前に構造から分かる可能性。必要な場合は `revision` と `snapshot_sha256` を `build` へ渡し、照会した版から成果物を生成する。 [実行入口の意味論](FILE_IO.md#ヘルプと名前付きオプションを持つ実行入口)

出力候補の検査を指定した入口は `publication_verification` に、発行先の仮引数ID `destination`、検査関数ID `function`、検査に渡す入口仮引数のIDの配列 `arguments` を返す。直和型の戻り値から観測を渡す場合は、その成功種類のIDを `success_variant` に返す。借用した候補を検査する入口は `candidate_type:"artifact_view"` を含む。CLIだけが受け取る宛先のIDは、戻り値を発行する場合は `returned_output`、畳み込みで候補を作る場合は `streamed_output` に返す。この書込みは実行ファイルの発行処理が行い、`entry_contract` の効果に含まれる。 [保存する作用条件の適用範囲](FILE_POLICY.md#ファイル効果を照会して保存条件にする)`output_stdout_on_dash:true` の入口は、発行先の一文字の `-` を標準出力として使える。検査関数が使う作用はその関数IDから確認できる。 [候補の検査](FILE_PUBLICATION.md#検査してから候補を発行する)・[戻り値の発行](FILE_PUBLICATION.md#戻り値のバイト列を発行する)

モードごとの作用を調べるときは `option_value` に名前付きオプションのラベル、真偽値、または `{"variant":26}` を指定する。`effect_scope.option_value` がその版のラベル、`effect_scope.argument` が仮引数に保存できる値。後の版にも同じ `argument` を指定すると、ラベルの改訂を追従できる。

真偽値のモードが選ぶ入口が仮引数をそのまま渡す直接呼び出しなら、選択先の作用を公開仮引数に対応付け、`effect_scope.scope` に `selected_call` を返す。前処理や外部呼び出しがある場合など、絞り込む根拠が不足すれば全モードの可能性を `whole_entry` として返す。`include_file_paths:true` はこの範囲のパス由来を付ける。名前付きオプションに属さない値は `unknown_cli_option_value`。`-` による標準入出力への切替や成果の生成は実行条件で照合する。

### 型とファイル作用で呼び出し先を探す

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

### 保存例で C の別名を選んで確定する

```sh
mizume call sqlite.spg.json alias_c_export '{"module":"SQLite","symbol":"prepare_for_job","case":{"inputs":[1],"expected_result":84}}'
```

`module` は候補を公開するモジュールの名前または ID。`names` で候補シンボルを限定できる。既知の保存入力を使うなら `case:{"from_requirement":42}` を指定する。型の合う候補のうち一つに一致し、他の候補がすべて記録上それと異なる場合、既存の C 宣言から別名を作る。元の宣言と関数を維持する。`inherit_examples:true` を指定すると選んだ入口の保持例も別名へ複製する。

確定前に保存済み条件を実行し、選定の根拠になった例を新しい C シンボルからも実行する。新しい入口での試験には同じ候補ライブラリと、保存済み入力・期待値を使う。`verified_alias_examples_count` は新しい入口で合格した例の数。保持例を追加するかどうかは `inherit_examples` の指定に従う。差分が同じ C 宣言の別名と指定時の保持例追加だけであることも検査する。成功応答は `status:"applied"`、確定リビジョン、新しい宣言と選択元の ID、照合に使った例の ID、検証済みの保存条件数を返す。`verified_change` は保持した既存ノード数、実行入口の保持、同じ関数と C 宣言を共有すること、追加した保持例数を示す。`ambiguous`、`unrecorded`、`conflicting`、`no_match` は保留。`revision` を省略すれば現在の確定版を使う。先に照会した版に限定するならそのリビジョンを送る。検査に失敗した場合は確定版を維持して診断を返す。

ネイティブ試験に5件以上失敗すると、失敗件数、影響を受けた入口ごとの件数、最大4件の代表例を返す。詳細が必要なら `diagnostics:"full"` を指定する。 [失敗の要約フィールド](VERIFICATION.md#確定直前に現在の合格版から回帰を修復する)

## 失敗した編集の再開

個別の編集失敗は 0 始まりの `diagnostics[].edit` を、構造・型検査の失敗は該当するノード ID を返す。応答には JSON を含む MCP テキストコンテンツを使う。対話的な作業版と Hole 候補の問い合わせは JSON Lines API から利用できる。

通常の `apply` は失敗すると作業版を破棄する。大きな編集には `"draft":"keep"` を指定できる。編集処理の失敗なら失敗の直前までに適用した部分、型検査や実行検証の失敗なら検査直前の作業版を、その MCP 接続内だけに保持する。最初の診断に `draft.revision`、`draft.next_id`、今回の `draft.applied_edits` が入る。必要な場合は `nodes` に `draft:true` と個別の `ids` を渡して読む。既定の照会やビルドは確定版に対して行う。

通常の `apply` と `draft:"keep"` は1件以上の編集が必要。`plan_c_byte_pipeline` は通常の `apply` に単独で指定し、その回は `verify` を有効にしない。

同じリビジョンで `"draft":"resume"` を指定し、修正や残りの編集だけを送る。初回の `verify`、再利用、呼び出しや公開移行の条件をそのまま適用する。編集なしで再検証する場合は `edits:[]`。破棄する場合は同じリビジョンに `"draft":"discard","edits":[]` を送る。接続を閉じた場合も保留版は消える。検証付き履歴修復・統合、成果物を発行する `deliver`、一往復で終了する `mizume call` は通常の確定方式を使う。 [頻度表での再実行](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/HISTOGRAM_BENCHMARK.md#失敗した構築を差分だけで再開する)

stdio の初期化を行う MCP 2025-11-25 と、その形を共有する旧版を対象とする。[MCP ライフサイクル](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle)、[MCP ツール仕様](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)。

## 接続時に渡すツール定義

通常の `mizume mcp PROJECT` と `mizume tools` は、`apply` と `deliver` に編集名と外側の引数を掲載する。個別の編集やノードを選んだら、`describe {"edit":"complete_pinned_result"}` や `describe {"kind":"function"}` で、その定義と参照先の型を取得できる。ツール単位の `describe` は接続時のスキーマを返し、`detail:"full"` または `detail:"compact"` を指定すると、その形式を取得できる。接続時にクライアントが編集の各フィールドまで検査する場合は `mizume mcp --full PROJECT` または `mizume tools --full` を使う。縮約版は起動引数 `--compact` でも選べる。Kernel はどちらの形式でも同じ引数と実行条件を検証し、クライアントは `apply` と `deliver` を個別に許可できる。 [MCP のツール定義](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)

編集・ノードと8ツールの引数は、Kernel が逆シリアライズする型から生成する。共通型は `$defs` で参照する。真偽値への整数の指定、整数幅の超過、`verify` で通常の検証と `api_case` を混ぜた要求は送信前に検査できる。対象 ID の存在や保持条件は Kernel が検査する。

### ノードと編集の項目を調べる

`describe {"kind":"fold_file","field":["output","rejected_state"]}` のように、`kind` または `edit` と一つ以上のフィールド名を順に指定する。返る `fieldSchema` はその値のスキーマと、そこで参照する定義を含む。ほかの項目との組合せを確認する場合は `field` を省略して `inputSchema` を取得する。

空の配列や未定義の項目には `unknown_schema_field` を返す。配列の要素や複数の形に分かれる項目の内部を指定した場合も同じ診断を返す。その項目までを指定して内容を確認する。`field` に `null`、配列以外の値、または文字列以外を含む配列を送ると `invalid_arguments` を返す。
