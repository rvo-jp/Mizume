# 既存エージェントとの接続
<!-- authority: agent -->

Codex CLI と Claude Code は、Mizume をローカルの stdio MCP サーバーとして起動できる。サーバーは設定された一つの SPG を扱う。専用モデルのセットアップは不要。

## 接続の設定

[開発版をビルド](../README.md#開発版の取得とビルド)した後、リポジトリのルートで次のように登録する。例では `demo.spg.json` を作業先とする。既存のプロジェクトを編集する場合は、対象 SPG の絶対パスを指定する。対象ディレクトリは事前に用意する。

```sh
codex mcp add mizume -- "$PWD/target/release/mizume" mcp "$PWD/demo.spg.json"
claude mcp add --transport stdio mizume -- "$PWD/target/release/mizume" mcp "$PWD/demo.spg.json"
```

同じプロジェクトを複数の MCP 接続から照会できる。接続は開いた確定版を基準にする。別の接続が保存しても、参照中のノード ID が同じまま別の版を指すことはない。自分の確定応答で基準が進む。別の接続で確定した版を使うには、保持中の作業版を処理してから `overview` に `refresh:true` を指定する。保存済みグラフが変わっていれば、以前の発行候補を破棄する。 [Codex の接続手順](https://developers.openai.com/codex/mcp/)、[Claude Code の接続手順](https://code.claude.com/docs/en/mcp)。

## シェルから同じ構造操作を呼ぶ

標準シェルを持つエージェントは 1 コマンドにつき 1 操作を実行できる。道具名、引数、成功時の JSON 本体は MCP と共通。道具の一覧は `mizume tools`、すべての入力スキーマは `mizume tools --full` で取得する。

```sh
mizume call demo.spg.json overview '{"names":["fee"]}'
mizume call demo.spg.json apply - < edits.json
```

最後の引数は JSON オブジェクト、または標準入力から 1 オブジェクトを読む `-`。`edits.json` には MCP の `apply` と同じ `revision` と `edits` を指定する。1 回ごとに Kernel がプロジェクトを開き、終了するとロックを解放する。成功時は終了 0、操作失敗時は標準出力に `diagnostics` を返して終了 1。確定後に発行先で衝突する `deliver` の結果は MCP と同様に `artifact.status` で確認する。

標準出力に応答を書けない場合は、標準エラーに `Mizume response I/O failed` を出して終了 1 になる。操作がすでに確定している場合もあるため、再送する前に `overview` で現行のリビジョンと変更対象を確認する。

MCP の `initialize` 応答の `instructions` に、接続時点の `revision` と最初の挿入に割り当てる `next_id` が入る。変更の対象と意味が既知なら、その値で最初の編集を送れる。接続中に確定した後は確定応答の新しいリビジョンを使う。クライアントが初期案内をモデルに渡さない場合や、対象の確認が必要な場合は `overview` で取得できる。 [MCP の初期応答仕様](https://modelcontextprotocol.io/specification/2025-11-25/schema#initializeresult)

別のセッションで取得したノード ID や編集案を使うときは、最初の `overview` に `include_snapshot_sha256:true` を加え、その応答の `revision` と `snapshot_sha256` を `apply` または `deliver` に渡す。`stale_snapshot` の場合は、現在の版で編集対象と前提を確認する。 [確定版の照合](PROTOCOL.md#構造操作プロトコル)

## MCP ツール

| ツール | 用途 |
| --- | --- |
| `overview` | リビジョン、入口、次の割当 ID、モジュール・トップレベル関数・要求の一覧を取得する。`module` にモジュール ID を指定すると所属関数を返す。`names` に関数名を最大 32 個指定すると、完全一致する関数だけを返す。 |
| `nodes` | ID で指定したノードを最大 32 件読み取る。`subtree`・`subtrees` は関数やブロックの包含ノードを取得する。大きな関数は `subtree_limit` で一度に取得する件数を増やせる。`incoming_to` は包含元、呼び出し元、変数参照元、要求リンクを取得する。 |
| `describe` | `{}` でノード一覧、`{"edit":"complete_integer_holes"}` で編集一件、`{"kind":"i32"}` でノード一種、`{"tool":"apply"}` でツールの入力スキーマ、`detail:"full"` で完全版を取得する。ノードの意味は [SPG ノード](NODES.md) を参照。 |
| `alias_c_export` | 指定した保存例に一意に合う C 公開入口を選び、同じ関数・宣言で別名を追加する。保存条件を実行してから確定し、他候補の結果が不明または複数の一致があれば保留する。 |
| `inspect_c_header` | 外部 C ヘッダーの指定した関数から型を取得する。バイト長や資源との対応を決めたら、`import_c_header` 編集で型と引数順を生成・照合できる。同じ編集の `wrapper` で型付きの公開関数も作れる。 [指定方法](PROTOCOL.md#外部の-c-ヘッダーから宣言を作る) |
| `apply` | 基準リビジョンに対して最大 256 件の編集を一度に検証・確定する。同じ MCP 接続内で失敗した作業版を保持し、修正分だけ送って再開できる。C ABI の固定引数付き入口は既存シンボルから一操作で生成できる。 [失敗した編集の再開](#失敗した編集の再開)・[C ABI の指定形式](PROTOCOL.md#c-公開関数の固定引数付き入口) |
| `build` | 確定版をプロジェクトディレクトリ内の新しいファイル名にビルドする。C 公開宣言を持つ SPG からは動的ライブラリ（`dylib`）、静的アーカイブ（`static_archive`）、`object`、`c_header` を生成できる。外部 C 関数の実装を照合するヘッダーは `c_import_header`。 [C 宣言からのヘッダー生成](PROTOCOL.md#c-および-c-向けヘッダーを生成する) |
| `verify` | 保存済みの自動受け入れ条件を確定版で実行する。`summary:true` で条件数と最大 4 件の診断を返す。`strict:true` は保存検査の失敗や未確認をツールのエラーとして返し、CLI では非ゼロで終了する。詳細照会の `checks` は実行入口、`function_checks` は公開関数、`structural` は保存した構造条件の検証結果。一意な修復候補があれば次の操作を `suggested_call` で取得できる。 [修復の適用条件](PROTOCOL.md#一意な修正の検証付き適用) |
| `review` | 基準スナップショットと確定版を比べ、変更・影響を受ける要求と公開境界、静的検査で残った課題を取得する。 [変更範囲と検証状況](#変更範囲と検証状況を確認する) |
| `deliver` | 最後の一括編集をネイティブ検証して確定し、検証に使用した実行ファイルまたは動的ライブラリを指定名で発行する。 |
| `recover` | Git HEAD と一致する SPG で公開関数や C 宣言の保持例、または直接保持した戻り値の同値条件が失敗した場合に、一意な修復を検証して確定する。 [探索・確定条件](PROTOCOL.md#git-履歴から参照版を選んで回帰を直す) |

一覧は ID 昇順で、包含部分木は既定で最大 64 件、ルートや参照元は最大 20 件ずつ返す。先頭の照会では `after` を省略する。`next_after` が整数なら次の照会の `after` に渡し、`null` なら終了する。`after:null` には終端を示す診断を返す。複数回の問い合わせを合わせて扱うときは、応答の `revision` が一致することを確認する。

MCP の入力スキーマは、指定した成果物に必要なファイル名の接尾辞を示す。動的ライブラリは macOS で `.dylib`、Linux で `.so` または `.so.1.2` のような版付きの名前を使う。静的アーカイブは `.a`、オブジェクトは `.o`、C ヘッダーは `.h`。 `build` に `revision` を指定すると、接続の確定版がそのリビジョンに一致する場合に生成する。`overview` の `snapshot_sha256` も渡すと、同じ番号を持つ別の版を区別できる。発行した `.a` に付ける C ヘッダーを別の工程で生成する場合は、発行時の版を指定する。

`nodes` で要求の保存条件を調べるときは `file_sizes_only: true` を指定できる。ID 指定・部分木・参照元の本文すべてで、ファイル条件に `file_sizes.setup` と `file_sizes.expect` が付き、各ファイル名にバイト数が対応する。0 は空ファイル、期待値の `null` はファイルの不存在を表す。関数例で `byte_view` の入力を持つ位置には `{"byte_count":数値}` を返す。ほかの引数と戻り値の期待値は通常どおり取得できる。必要ならサイズ指定を外した `nodes` で内容を取得する。同じバイト列を新しい関数例に使う場合は、`apply` の [`derive_example`](PROTOCOL.md#保存済み入力を再利用して関数例を追加する) で要求 ID と 0 始まりの入力位置を指定できる。

承認した参照実装と旧入口の保持例がある場合は、`inherit_reference_examples` で新しい API の期待値を一括登録できる。入力や期待値を個別に取得する代わりに、確定済みの旧入口、参照コミットと関数、戻り値の対応を指定する。 [参照からの引き継ぎ](PROTOCOL.md#承認した参照実装から保持例を引き継ぐ)

`subtrees` に `{root, after?, max_depth?, matching?}` を最大 8 個指定すると、同じ確定リビジョンの部分木と、任意の `incoming_to` の参照元を一度に取得できる。各ルートの結果と `next_after` は指定順で返す。トップレベルの `after` は、同時に指定した参照元の続きに使う。既定では 64 件の枠をルート数で等分し、端数を切り捨てる。`subtree` または `subtrees` と併せて、ルート数から 128 までの `subtree_limit` を指定できる。明示した枠は、残りノードが少ない部分木から配分し、余った分を残りの部分木に回す。

`subtree` と併せて `max_depth` を指定するか、`subtrees` の各要素に `max_depth` を指定すると、その深さまでの包含ノードを取得する。ルートは深さ 0。関数を深さ 2 で取得すると、本体直下の宣言や分岐の ID が分かる。関係するブロックを別のルートとして掘り下げられる。値の範囲は 0 から 128。ページ送りでは同じルートと深さを指定する。

`matching` に `{"name":"digits"}` または `{"literal":9}` を指定すると、部分木から宣言名またはリテラルが完全一致するノードを取得する。リテラルは `i32` と真偽値に対応し、初期化式などへの参照 ID は照合対象から外れる。各結果の `parent` には部分木内で直近の包含親の `{id, node}` が付き、ルート自身の親は `null` になる。`max_depth` と組み合わせられ、ページ送りでは同じルート、深さ、照合条件を使う。

`incoming_kind:"requirement"` を加えると、要求からの参照に絞ってからページを区切る。`call` や `c_export` も指定できる。`binding` にはバッファの借用や切り詰めが含まれ、共有アーカイブへの参照などは `reference` で返る。一つの参照元から複数の辺がある場合は、専用の種類、包含、汎用の参照の順で優先する。続きの取得では同じ種類と `next_after` を指定する。

`incoming_to` と併せて `incoming_context: true` を指定すると、そのページの各参照元に `node` と `parent` が付く。`node` は参照元の SPG ノード、`parent` は直近の包含親の `{id, node}`。包含親のない参照元では `parent` は `null`。局所変数の読取りを含む比較式などを、参照元の ID から個別に再取得せずに確認できる。

API の使い方を調べる場合は `overview` に `view:"public_api"` と関数名またはモジュール名・ID を指定する。モジュールの公開関数について、現在のリビジョン、モジュール名と ID、関数の署名と ID、関数を単独で直接指定した要求を返す。必要なら `include_file_effects:true` や `include_file_paths:true` を加える。読み書きで対象を探す場合は `file_effect` で絞れる。実装は ID を指定した `nodes` で取得できる。

```sh
mizume call project.spg.json overview '{"view":"public_api","names":["normalize"]}'
```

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

承認した観測を保存するには `apply` の `derive_example` に入力元の要求 ID と対象を指定する。`inputs` を省略すれば全引数を再利用できる。戻り値の期待値を変える場合だけ `expected_result` を指定する。 [保存例を再利用する操作](PROTOCOL.md#保存済み入力を再利用して関数例を追加する)

`overview` に `include_nodes: true` を指定すると、現在のページのルートと包含子孫を ID ごとの `nodes` マップで一括取得できる。関数名やモジュールで絞り込むと表示された関数が起点になる。呼び出し先や要求から実装への参照はたどらない。マップの非整形 JSON が 12 KiB を超えると、ルート一覧に `nodes_omitted: "byte_limit"` を添える。残りのバイト数に収まる部分木があれば、`partial.roots` にそのルート ID を、`partial.nodes` に当該部分木の全ノードを返す。ページの ID 順に各ルートを試し、収まらない部分木を飛ばして後続を調べる。未収録の関数は名前で絞るか `nodes` の部分木照会で取得する。

`overview` に `include_node_guide: true` を指定すると、`node_guide` に `describe` と同じノードの型とフィールドの説明が付く。初めて扱う種類のノードを作る際に、リビジョンと説明を一度に取得できる。

`overview.names` はモジュールに所属する関数も返し、`module` と組み合わせるとそのモジュール内に限定する。所属関数の要約には `module` と `exported` が付く。本文を取得しない名前照会では、戻り値の型に加え、`parameters` に引数名と型を宣言順で返す。引数情報は 1 ページあたり合計 2 KiB 以内とし、収まらない関数では引数の件数を返す。詳細が必要なら、得られた関数 ID を使って `nodes` で対象を絞る。

`apply` に `revision` と `edits` を送る。編集の形は [JSON Lines の操作](PROTOCOL.md) の `insert`、`replace`、`remove`、`set_entry`、`set_requirement_retained`、`extract_parameter`、`introduce_variant`、`repair_literal` と共通。対象関数内で値が一意なら `literal:{"value":3}` のように指定できる。定数を引数化すると Kernel が型を決定し、対象の呼び出しを一括更新する。新しい引数と各呼び出しの従来値にも ID を割り当てる。通常の挿入ノードには、`overview` の `next_id` から順に ID が割り当てられる。同じ一括編集の中で、後から挿入するノードも参照できる。成功応答には新しいリビジョンと `inserted` の編集番号・割当 ID が返る。

既存のモジュールに公開関数を加える場合は `export_function` にモジュールと関数の ID を指定する。新規関数の挿入と一緒に適用でき、公開一覧を取得して組み直す作業は Kernel が引き受ける。 [指定と確定時の検査](PROTOCOL.md#モジュールへ公開関数を加える)

既存公開関数を保ち、新しい引数付き API を公開する場合は `introduce_variant` で呼び出し元モジュールを指定する。 [互換性を保つ引数化](PROTOCOL.md#公開関数の互換性を保つ引数化)

連続するスカラー引数を既存レコードのフィールドへ束ねる場合は `pack_parameters` を使う。旧署名を保ち、指定モジュールの呼び出しと保存済みの直接例をまとめて移行できる。 [引数をレコードにまとめる操作](PROTOCOL.md#連続する引数をレコードにまとめる)

移行したモジュールが後続版で旧入口を直接使うことを制限する場合は、保持要求に `forbid_calls` を設定する。合意した例外は関数 ID で示す。 [旧入口の利用範囲](PROTOCOL.md#モジュール内の旧関数の直接呼び出しを制限する)

旧入口の委譲契約が確定版にあれば、`enforce_call_scope` で制限違反を一括で修復できる。編集の再開でも、制限を保存する変更と同時にも使える。 [呼び出しによる違反の修復](PROTOCOL.md#モジュール内の旧関数の直接呼び出しを制限する)

公開関数を残す移行は `introduce_variant` にモジュール名・関数名・定数値・呼び出し側モジュール名を指定できる。リビジョンが分かれば対象 ID の照会を省ける。 [指定例](PROTOCOL.md#公開関数の互換性を保つ引数化)

ライブラリの API 変更では、対象名を `overview.names` で指定し、`apply.call_policy` で既存の全呼び出しに対する引数の定数条件を確定時に照合できる。 [指定形式と保証範囲](PROTOCOL.md#呼び出し時の引数条件)

保持した要求は `overview.roots` の `retained: true` で探せる。初回に入口の Hole と要求を一緒に確定し、実装セッションではその入口を完成させる。意図的な仕様改訂には要求 ID を指定した `{"op":"set_requirement_retained","id":6,"retained":false}` を使う。 [保持と改訂の意味](DESIGN.md#編集と永続化)

`apply` に `verify: true` を加えると、作業版に保存した実行可能な受け入れ条件をすべてネイティブ実行で検証し、合格時に確定する。応答の `verified_requirements` は合格した要求 ID の一覧。条件が 0 件なら `no_executable_requirements`、不合格なら要求 ID 付きの `acceptance_failed` または `function_example_failed` を返す。同じセッションで直近の実行結果を再利用する場合は `reuse: true` を加える。関数例と実行ファイルの再利用件数を、それぞれ `reused_function_checks` と `reused_executable_checks` に返す。不合格の診断では `acceptance.expected_exit_code` と `acceptance.actual`（`exited` と実際のコード、`timed_out`、または `terminated`）を確認できる。ファイル条件の不一致があれば `acceptance.failed_files` に該当名が入る。手動確認の要求は実行件数に含まれない。

### 型とファイル作用で呼び出し先を探す

利用側が許せるファイル作用を決めている場合は、`for_call` を `view:"public_api"` と名前またはモジュールに加える。署名に条件があるときは `parameters` と `returns` を指定する。型が要件に含まれなければ省略でき、省略した型は選ばれた候補に表示する。次の照会では、署名を事前に取得せず、引数0からの読み取りと引数1への書き込みを許す保持契約を使える入口を探す。指定する位置は0始まりで、`path` 引数に限る。

```sh
mizume call project.spg.json overview '{"view":"public_api","module":"processing","for_call":{"require_retained":true,"allowed_file_effects":[{"effect":"read","argument":0},{"effect":"write","argument":1}]}}'
```

全候補を一度に評価し、`coverage` に適合・署名の不一致・許可外の作用・未確認の件数を返す。一意なら `status:"unique"` と `entry`、複数の適合なら `ambiguous` と最大4件を返す。未確認候補があり適合が一意に確定しない場合は `unknown` と根拠を返す。候補が全件不適合なら `no_match` と、ファイル作用で除外した候補の根拠を最大4件返す。由来が引数なら、許可範囲から外れた引数の位置 `argument` も表示する。長い関数名は省略し、ID で照会できる。

後続リビジョンでも同じ上限を守る必要があれば、`for_call` に `require_retained:true` を加える。Kernel は現在の実装を照合し、同じ制約か、より狭い許可を持つ保持契約が一つあり、現行の全対象を検証できる候補を選ぶ。

成功時の `entry.file_contract` は根拠の要求 ID。`entry.module_name` でモジュール名を取得できる。適合・未確認候補の `file_policy_evidence` は、契約がその候補を覆う `target` と宣言済みの許可を最大8件返す。`permission_count` は宣言した許可の総数で、省略された許可は要求 ID から取得できる。未確認の理由に含まれる `pending.target` は、同じ契約の検証が残る入口であり、適用対象のモジュール ID と区別する。

該当する保持契約が見つからない候補は `coverage.missing_retained_file_policy` に数え、該当しても確認できない契約は `unknown` と理由を返す。複数の異なる保持契約の組み合わせによる証明はこの照会の範囲外。

引数位置で要求した制約には、位置で宣言した保持契約か、同じ作用を禁止した契約を照合する。仮引数 ID に結び付いた宣言には、引数の並べ替え後も同じ ID に作用を許す意味がある。

`allowed_file_effects:[]` は読み取りと書き込みの両方を許さない。`"read"`、`"write"` はその種類を任意のパスで許す。型と許可範囲の一致を調べる照会で、どの分岐が実際に動くか、実行結果、パス同士の実ファイルの同一性は別に確認する。解析は現行の確定リビジョンに対して行い、今後も守る条件は保持要求に保存する。外部 C 呼び出し・Hole・パスの由来が不明な場合に、候補を保証済みとして扱わない。現在は Mizume の公開関数が対象で、`case` やページ送りとは個別に使う。 [判定の実測](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/API_PRESENTATION.md#型とファイル作用をもとに公開入口を絞る)

### 保存例で C の別名を選んで確定する

```sh
mizume call sqlite.spg.json alias_c_export '{"module":"SQLite","symbol":"prepare_for_job","case":{"inputs":[1],"expected_result":84}}'
```

`module` は候補を公開するモジュールの名前または ID。`names` で候補シンボルを限定できる。既知の保存入力を使うなら `case:{"from_requirement":42}` を指定する。型の合う候補のうち一つに一致し、他の候補がすべて記録上それと異なる場合、既存の C 宣言から別名を作る。元の宣言と関数を維持する。`inherit_examples:true` を指定すると選んだ入口の保持例も別名へ複製する。

確定前に保存済み条件を実行し、選定の根拠になった例を新しい C シンボルからも実行する。新しい入口での試験には同じ候補ライブラリと、保存済み入力・期待値を使う。`verified_alias_examples_count` は新しい入口で合格した例の数。保持例を追加するかどうかは `inherit_examples` の指定に従う。差分が同じ C 宣言の別名と指定時の保持例追加だけであることも検査する。成功応答は `status:"applied"`、確定リビジョン、新しい宣言と選択元の ID、照合に使った例の ID、検証済みの保存条件数を返す。`verified_change` は保持した既存ノード数、実行入口の保持、同じ関数と C 宣言を共有すること、追加した保持例数を示す。`ambiguous`、`unrecorded`、`conflicting`、`no_match` は保留。`revision` を省略すれば現在の確定版を使う。先に照会した版に限定するならそのリビジョンを送る。検査に失敗した場合は確定版を維持して診断を返す。

ネイティブ試験に5件以上失敗すると、失敗件数、影響を受けた入口ごとの件数、最大4件の代表例を返す。詳細が必要なら `diagnostics:"full"` を指定する。 [失敗の要約フィールド](PROTOCOL.md#確定直前に現在の合格版から回帰を修復する)

### 検証した成果物を発行する

`deliver` は `revision`、`apply` と共通の `edits` と任意の `call_policy`、`build` と共通の `output` を受け取る。既定の `artifact:"executable"` には終了コード条件が少なくとも 1 件、`artifact:"dylib"` と `artifact:"static_archive"` には C 公開宣言を対象にした実行例が少なくとも 1 件必要。静的アーカイブは、その `.a` をリンクして検査する。指定した成果物を作業領域で作り、全ネイティブ試験が合格すると確定する。応答には `revision`、`inserted`、`verified_requirements`、確定前後の構造差分 `changes`、発行結果 `artifact` が入る。`artifact.status` が `published` なら `artifact.output` に検証した成果物がある。開始時に出力名が使用済みの場合、検証に失敗した場合、SPG を保存できなかった場合は、その編集を取り消す。 [静的アーカイブの発行](PROTOCOL.md#確定版の-c-公開関数を静的アーカイブにする)

承認済みのリリースを継承する場合は `preserve_from` にその完全な Git コミット ID を指定する。今回の保存条件の検査に加え、確定予定の版に対して `preservation` と同じ旧契約の検査を行い、`passed` の場合に発行する。基準版からの回帰があれば `release_preservation_failed`、条件の改訂や未確認事項が残れば `release_preservation_needs_review` を返し、編集も発行も取り消す。診断には基準 ID、件数、少数の事例が入る。

新しい要求を実装前に承認する場合は、同じ SPG に保持付きの実行例・委譲・ファイル条件を保存し、そのコミットの完全な ID を発行時の `plan_from` に指定する。計画版には、まだ合格していない実行例や Hole があってよい。候補で各条件の ID と内容を照合し、実行または静的検査で満たしたことを求める。`planned_requirements` に計画の ID と確認件数を返す。条件の消失・改訂・未確認は `planned_requirements_unmet` として発行・確定を取り消す。自由記述だけの保持要求は `manual` に数え、別途判断する。計画には機械で確認できる条件が一件以上必要。承認済みの旧版も守る場合は、`preserve_from` と `plan_from` を併用する。発行する側が承認した ID を指定する。 [発行と取り消しの試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_plan.py)

計画条件の消失や書き換えは、ネイティブコンパイラを起動する前の `stage:"plan"` で検出する。`matched` は候補にそのまま残る条件数。この段階で止まったときの `satisfied` は 0 件。残った条件の合否は `stage:"verification"` で確認する。保存した復旧方針 `preserve_reference:true` も計画条件に含み、同じ定義と有効な対象が残ることを確認する。実際の復旧では、保存例と参照版の観測を使う。 [早期拒否と復旧方針の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_plan.py)

同じ MCP 接続で発行候補を検証してから承認する場合は、対象を満たす実行ファイルを `retain_preflight:true` で保持できる。承認後の `deliver` には、検証結果のハッシュを `publish_preflight_sha256` に指定する。 [同じ接続で保持した候補の発行](PROTOCOL.md#同じ接続で保持した候補を発行する)

旧契約の一部を意図して改訂する場合は、両コミットに加えて候補版の要求 ID を `revise_requirements` に最大 64 件指定する。各 ID に対し、旧版の保持条件と、同じ対象・検査種別で内容を更新し承認済み計画どおりに合格した保持条件を照合する。発行結果の `preservation.approved_revisions` に対象を記録する。ほかの旧契約と C 公開宣言にも通常の照合を適用する。対象の除去、検査種別の変更、未確認の条件はこの操作では承認できない。 [許可した改訂と対象外の回帰を区別する試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_plan.py)・[LZ4 の再発行](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/LZ4_COMPATIBILITY.md#固定値の正当な改訂を発行する)

1つの対象に結び付く多数の条件をまとめて承認する場合は、両コミットに加えて `revise_requirements_for` に候補版の関数・公開宣言などの対象 ID を一つ渡す。Kernel が旧版でその対象だけに結び付いた保持要求から、承認計画で内容が変わった条件を選ぶ。対象と検査種別が同じで、候補の条件が計画に含まれて検証に合格することを要求する。対象内の削除や検査種別変更、該当条件がない指定は拒否する。両方の選択方法を併用できない。結果の `preservation.approved_revision_scope` は対象、件数、先頭4件までの要求 ID を返す。 [大量の改訂と別対象の回帰を区別する試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_plan.py)

候補版の旧実行例には、発行予定の実行ファイルを使う。引数、事前ファイル、期待する終了コード・出力ファイルが現在の試験と同じ場合は、同じ発行操作で得た合格を再利用する。旧条件が異なる場合は、この実行ファイルを旧条件で実行する。基準版は、基準コミットのアーカイブと実行ファイルで確認する。 [版を区別した検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_archive.py)

動的ライブラリを発行する場合も、候補版の C 例は発行予定のライブラリをロードして実行する。旧例は公開名とシグネチャが対応する候補の入口で確認する。要求 ID、入口、引数、戻り値と出力バッファの期待値が一致する場合は、同じ発行操作の合格を再利用する。旧条件が異なる場合は、発行予定のライブラリでその条件を検査する。基準版は基準コミットのアーカイブとライブラリで確認する。新旧条件の照合後に、同じファイルを指定パスで利用できるようにする。 [C の例を指定する方法](PROTOCOL.md#公開関数の戻り値を保存する)・[発行ファイルと観測の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_archive.py)

編集を含むときは SPG の保存後に成果物を発行する。確定直後に他のプロセスが出力名を取得した場合などは、確定したリビジョンと `artifact.status: "failed"`、`artifact.diagnostics` が返る。応答を受け取る前にセッションが切れた場合は、再接続して `overview` のリビジョンと出力先を確認する。

発行担当が旧ライブラリの検証結果を承認している場合は、その完全な Git ID を `preserve_from` に、記録ファイル名を `baseline_evidence` に渡せる。旧結果を参照し、今回発行するライブラリの条件は実行して確認する。 [承認した旧観測を発行に使う](PROTOCOL.md#承認済みの旧実行結果を引き継ぐ)

発行を再試行する際は、確定したリビジョンと同じ承認条件、新しい出力名を `deliver` に渡し、`edits:[]` を指定する。保存済みのリビジョンと SPG を維持し、発行候補そのものを最初から検証する。開発と発行を別工程にする場合も同じ操作を使える。発行担当が提出版のリビジョンを指定し、信頼する設定から旧版と計画の承認 ID を渡す。 `build` は確定版から開発用の成果物を生成し、`status:"built"` を返す。保存した動作例が失敗する版でも、コンパイルに成功すれば生成できる。引き渡す工程では `deliver` の `artifact.status:"published"` を確認し、`artifact.sha256` を受け渡したファイルと照合できる。 [別工程での LZ4 の発行](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/LZ4_COMPATIBILITY.md#提出された版を変更せずに発行する)

個別の編集失敗は 0 始まりの `diagnostics[].edit` を、構造・型検査の失敗は該当するノード ID を返す。応答には JSON を含む MCP テキストコンテンツを使う。対話的な作業版と Hole 候補の問い合わせは JSON Lines API から利用できる。

`apply` と `deliver` に `"receipt":"summary"` を指定すると、確定後の応答には `verified_requirements_count` で合格した実行条件の件数を返す。`deliver` の構造差分は `change_counts` に追加・削除・更新の件数と入口の変更の有無を返す。発行結果、リビジョン、挿入 ID、操作の結果、旧契約と計画条件の判定は合わせて確認できる。条件や差分の ID が必要な操作では `"receipt":"full"` を使うか、この指定を省略する。失敗例の要約は `"diagnostics":"summary"` で指定する。 [診断の内容](PROTOCOL.md#確定直前に現在の合格版から回帰を修復する)

アプリのビルド例では `receipt:"summary"` を指定する。現行19アプリをそれぞれ空のSPGから組み立て、接続の初期応答を含むMCP応答を計った。全件の合計は70,311バイトから21,646バイトになった。`jsonl-sum` は7,777から1,138バイトになった。両方式で発行物のSHA-256、SPG、発行条件数を照合した。 [アプリごとの応答量](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/file-reports/delivery-receipt-bytes.json)

### 発行環境で承認条件を固定する

CI や発行担当が管理するプロセスに `MIZUME_RELEASE_POLICY` を設定すると、`deliver` が指定ファイルの承認条件を自動で使う。エージェントは提出リビジョン、編集、出力名を送ればよい。承認と矛盾する追加引数はコンパイル前に拒否する。発行設定から補える引数は省略できるため、カタログには値を明示したときの矛盾を記載する。`max_fold_buffer_bytes` を固定すると、その実行ファイルで使う畳み込みの入力バッファを配布先の上限までに抑える。発行担当はエージェントから独立してこの設定ファイルと環境を管理し、`deliver` が受理した成果物を配布対象にする。 [設定形式と適用条件](PROTOCOL.md#発行に使う承認を環境で固定する)

既存の性能測定や利用側の検査プログラムは `native_probe` に固定できる。候補を自分で比較する場合は、同じ確定版・同じ承認で `deliver` の `dry_run:true` を使う。`artifact.status:"verified"` の候補を確認し、選んだ編集を通常発行する。どちらも発行担当の設定を使って成果物を検査する。 [発行前の比較](PROTOCOL.md#確定前に発行候補を比較する)・[ネイティブ試験の承認](PROTOCOL.md#既存のネイティブ試験を発行条件にする)

ホストが固定した発行計画、結果列、区間の契約で候補を選ぶ場合は、`deliver` の `selection.candidates` に候補名と個別の編集を渡す。共通の編集は `edits` に一度記述する。Kernel が候補のビルド、診断、発行までを行う。計測値を指定しない場合は合格が一つに決まると発行する。保存条件で確認できた違反は該当候補だけを除外し、証明が未確定なら候補選択を保留する。複数の候補が合格した場合は、候補を選ぶ判断が利用側に残る。 [選択要求と判定の詳細](PROTOCOL.md#一回の要求で選択して発行する)

合格した試行が `preflight_sha256` を返した場合は、通常発行に `expected_preflight_sha256` として渡す。`preflight_allocation_nonce` も返った場合は、その値を同名の引数として併せて渡す。`release_preflight_changed` を受けた場合は、現在の基準・編集と承認で試行をやり直す。 [発行時に一致を要求する方法](PROTOCOL.md#確定前に発行候補を比較する)

発行担当が検査の計測値を設定している場合は、合格時の `native_probe.metrics` または不合格時の `diagnostics[].release_probe_metrics` を使って、実測値と閾値を確認できる。 [計測値を受け取る条件](PROTOCOL.md#既存のネイティブ試験を発行条件にする)

### 既存の共有ライブラリを承認済み契約で検査する

```sh
mizume check-library approved.spg.json build/libdecoder.dylib include/decoder.h
```

CI では、契約ファイルを発行担当が承認した版から読み出し、検査する共有ライブラリを通常の Rust・C++ などのビルドで作る。第3引数の公開ヘッダーを指定すると、対象シンボルの C 宣言を Clang で照合してから実行する。契約ファイルの関数本体は型付き Hole でもよい。対象は C 公開宣言に直接結び付いた保持例で、出力バッファには期待バイトを記録する。

配布物への公開名のリンクを先に確かめる場合は、使用する構成で必須の名前と元のヘッダーを `check-header-link` に渡す。関数ごとの実行例を用意する前に検査できる。 [リンクの確認](PROTOCOL.md#公開ヘッダーで配布ライブラリのリンクを確認する)

指定ファイルの写しを作成して各例を実行し、全件合格で終了コード 0 を返す。戻り値とバッファの観測は専用の出力ファイルで受け取り、ライブラリの標準出力・標準エラーから独立して判定する。レスポンスの `baseline_evidence` は、契約のハッシュ、照合したライブラリの SHA-256、合格した保持例の ID を含む。失敗例は同じ診断コードと要約で確認できる。相対パスで配布物内の依存を読み込むライブラリには、`--bundle dist/runtime.json` を指定する。 [配布物の指定と検査](PROTOCOL.md#配布物のファイル配置も引き継ぐ)

Mizume で同じ公開境界を実装する場合、応答の `baseline_evidence` の値を承認対象の SPG と同じ Git コミットに保存し、`deliver` の `preserve_from` と `baseline_evidence` に指定できる。発行時に候補ライブラリを実行する。 [zlib の Rust・C++ からの引き継ぎ](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/ZLIB_COUNTS.md#既存言語でビルドした旧版を引き継ぐ)

### 旧ライブラリから保持例の候補を作る

公開境界を `declare_c_contracts` などで準備する。入力ファイルには対象の公開 ID と、要求文、論理引数、出力用の初期バイト列を書く。処理系は実際の C ABI を使い、同じ入力を別プロセスで二回ずつ実行する。戻り値・出力バッファ全体が一致した場合に候補を返す。

```json
{"export":6,"cases":[{"statement":"正常なブロックの展開結果を保持する","inputs":[[16,90],{"output":{"initial":[0]}}]}]}
```

```sh
mizume observe-library contract.spg.json build/libdecoder.dylib include/decoder.h inputs.json > observed.json
mizume call contract.spg.json apply '{"revision":1,"edits":[{"op":"retain_c_observations","observations":"observed.json"}]}'
```

旧版が仕様を満たすと判断できる入力と、出力領域の全体を比較できる例を選ぶ。候補 JSON の結果を確認してから、出力に含まれる確定リビジョンを `apply` に指定する。Kernel は記録元の SPG のハッシュを照合し、各例を一つのトランザクションで追加する。登録後の承認記録は `check-library` で取得できる。 [件数とサイズの上限](PROTOCOL.md#旧ライブラリから保持例を準備する)・[zlib の実測](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/ZLIB_COUNTS.md#旧バイナリが返す値を保持例にする)

入力を保存済みなら、`cases` に `{"from_requirement":42}` を指定して再利用できる。古い出力期待値を転記する工程は省ける。新しく観測した結果を承認してから保存する。 [再利用の計測](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/C_HEADER_BINDINGS.md#保存された入力を外部ライブラリで再利用する)

同じ入力で複数の入口を比べるときは、入力ファイルに `exports:[6,12]` と共通の `cases` を指定する。確認後、一つの `retain_c_observations` で入口ごとの例と要求 ID をまとめて取得できる。

### 変更範囲と検証状況を確認する

たとえば `mizume call candidate.spg.json review '{"base_commit":"HEAD","revision":2}'` で、作業ツリーの SPG を Git に保存した同じパスの版と比較できる。基準にする完全なコミット ID も指定できる。続きの照会では応答の `base_commit` を再指定して比較対象を固定する。Git の履歴がない場合は `{"base":"before.spg.json"}` を使い、同じディレクトリに基準版を置く。MCP にも同じ引数を渡せる。

応答には両版のリビジョン、ノードの追加・削除・更新件数、影響を受ける要求・公開境界・関数の件数が入る。包含と参照を両版で追い、呼び出し元とその要求まで辿る。既定の `section:"requirements"` では、要求を `added`、`removed`、`revised`、`affected` のいずれかで示す。`affected` は要求の定義が同じで、参照する部分に変更があったことを表す。`section:"requirement_changes"` で定義が変わった要求に絞れる。従来の版で保持されていた要求の改訂・削除件数は `impact.revised_or_removed_retained` に入る。要求や C 公開宣言を改訂した行の `changed_fields` は、期待値・入力・宣言上のシンボルなどが変わった箇所を示す。

影響の理由を一件詳しく調べるには `{"section":"impact_path","target":52}` を使う。`before` と `after` に、それぞれの版で対象から一つの変更箇所まで辿れる最短の依存経路を返す。途中の ID と関数などの名前を示し、長い経路は中央を省いて `omitted_steps` に数える。経路が見つからない側は `null`。変更された要求との直接リンクや、実行例が使う入口・読み取り上限が理由の場合も、その関係を示す。経路は静的な影響の手掛かりで、入力がその経路を実行するかは別の検証になる。

`section:"boundaries"` は実行入口、モジュールの公開関数、C 公開宣言を示す。`direct_requirements` は対応する関数を直接指定する要求・実行例の件数。たとえば C 公開宣言の行に実行例があっても、C ABI を通した外部利用側の試験結果は別に確認する。`section:"functions"` は影響を受けた関数の ID を返す。各ページは ID 順に最大 20 件で、続きがある場合は `next_after` を同じ `section` の `after` に渡す。比較中は基準版を固定し、最初の応答のリビジョンを指定する。

`section:"file_effect_changes"` では、影響を受ける公開関数、実行入口、C 公開宣言のファイル作用を両版で比較する。`file_effect_changes` に対象件数、パスへの可能な作用が増減した境界の件数、両版の未確認件数を返す。各行の `added_possible_access` と `removed_possible_access` に、該当する読み書きと引数位置を各最大4件、その作用にたどり着く根拠とともに返す。`argument:null` はパスの由来が不明な作用。外部呼び出しや Hole に到達する境界も行に載り、`unknown_before`・`unknown_after` に理由を示す。通常どおり `next_after` で20境界ずつ取得する。比較は可能な引数の由来を扱い、実行された分岐、同じパスが実際に指すファイル、保存された制約の合否は別に検査する。 [バイト頻度表での確認](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CHANGE_REVIEW.md#保存例を通るファイルの書き込み先変更を示す)

公開 SPG 関数の戻り値を全入力で比較するには、`review` に `section:"equivalence"`、候補版の関数 ID `target`、承認した完全な `base_commit` を指定する。`base_target` は基準版の同じ関数の ID。対象は同じ署名の純粋な関数。入出力と内部値には `i32`、`bool`、`size` と、それらをフィールドに持つレコードを使える。レコードはフィールドの ID と型で照合する。不変の `i32_table` は範囲外の既定値を含めて検証する。宣言順を変更しても比較でき、フィールドを追加・削除した場合は署名が異なる。承認版と候補版が同じ手順でバイトビューを走査する場合は、1バイト更新の同値性から走査全体を検証できる。対応しないループ、再帰、外部 C 呼び出しに到達すると `unsupported` と該当ノードを返す。実行環境の `PATH` に `z3` を用意するか、`MIZUME_Z3` に実行ファイルの絶対パスを指定する。ソルバーが未導入または十分な時間内に判定できない場合は `inconclusive`。`equivalent` は対応する SPG の演算モデルで、両版の戻り値が異なる入力がないことを表す。`different` には両版でネイティブ実行を確認した `inputs`、`baseline_result`、`candidate_result` が入る。統合で番号が移ったレコードの値は、双方を候補のフィールド ID で表示する。 [比較の設計と限界](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SCALAR_COMPATIBILITY.md)

`review` の `section:"postcondition"` は、`target` の入力と戻り値に対し、完全な `base_commit` の公開関数 `base_predicate` がすべての入力で真になるかを調べる。条件関数には対象と同じ引数に続けて結果を渡す。スカラーとレコードを使う純粋な計算を対象にする。`postcondition.status` が `violated` の場合は、対象と条件をネイティブで再実行した反例 `inputs` と `result` を返す。同じ条件を発行や統合で検査するには、保持要求に `postcondition` を保存する。 [永続化と確定時の検証](PROTOCOL.md#承認した出力条件を確定に使う)・[出力条件の実証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/RESULT_POSTCONDITIONS.md)

繰り返し検査する比較は、承認したコミットを `preserve_result_from` として保持要求に保存できる。対象にモジュールを指定すると、承認した版の公開関数すべてを一つの要求で照合できる。公開するレコードの一項目だけ維持する場合は、対象を関数にし、`preserve_result_from` に `commit` と `field` を指定する。受理範囲の改訂では `domain` を使って、維持する入力と観測値を指定できる。後続の `deliver` では、エージェントが別途比較を依頼しなくても条件を検査する。レコード引数の対応を過去の承認版に戻す場合は、`restore_result_fields` に要求とその版を指定する。 [発行条件の保存と改訂](PROTOCOL.md#承認した戻り値の互換性を発行条件にする)・[受理範囲の改訂](PROTOCOL.md#受理範囲の改訂で既存の結果を引き継ぐ)・[フィールド対応の復旧](PROTOCOL.md#承認済みのフィールド対応を復旧する)

保存例を通った変更でも、保持した戻り値の同値条件に反例がある場合は `recover {}` を使える。承認版から公開関数一つを直し、依存する公開入口の条件も確かめられた場合は、確定リビジョンと修復した `restored_expression` または `restored_affine_body` を返す。発行する場合は、そのリビジョンと空の `edits` を `deliver` に渡して検証済みの成果物を生成する。 [確定条件と診断](PROTOCOL.md#git-履歴から参照版を選んで回帰を直す)

`section:"prior_c_abi"` は両版に宣言された C 公開関数をシンボル名で対応付ける。旧宣言の保存、名前の消失、名前を保ったシグネチャ変更、新しい名前を数える。消失、宣言変更、仮引数の対応変更がある行を `items` に最大20件ずつ載せる。引数の型の違いは先頭 4 件、引数数は宣言上の数で、バイトビューはポインタと長さをまとめて 1 個と数える。旧形式の `arity` は `i32` の引数と戻り値を持つ宣言として比較する。同じ追跡系統の同じ関数で、同じ仮引数の並びだけが変わり、Cの宣言が維持された場合は `changed_parameter_bindings` に数える。行の `arguments` はCの物理引数位置、値・アドレス・長さの別、基準版と候補の仮引数IDを最大4件示す。これは割り当ての変更の報告で、旧版の結果との一致判定は保存例や独立したC利用側の実行で行う。

同じ MCP 接続で Git の基準コミットと候補のリビジョンを固定すると、静的比較の結果を再利用する。候補を確定し直すか、別の基準コミットを指定すると比較を更新する。実行を指定した旧例は、その照会で実行する。

`checked.static` は両版の静的妥当性検査の結果で、Hole や判断待ちの構造条件は `pending` に数える。要求の `native_example` は実行例の有無を表し、結果は `verify` で取得する。`verify` の厳密モードで未解決のファイル効果や委譲条件がある場合は、要求 ID と `pending_condition` を返す。保持された条件については同じ診断が `deliver` の事前検証と確定を止める。ファイル読み取りの上限は実行時の条件として表示する。自由記述の要求の充足、外部利用側の互換性、変更の意図は独立したレビュー対象となる。

両版で ID を追跡している場合は共通の系統を要求し、割り当ての由来でノードを対応付ける。統合などで番号が変わったものは `relocated_nodes` に数え、該当行の `id` は候補での番号、`base_id` は基準版での番号になる。削除されたノードの番号が候補の別ノードと重なる場合は、行の `id` をレビュー内だけの照会キーとし、基準版の番号を `base_id` に返す。続きの取得には常に `next_after` を使う。`identity:"node_numbers"` の場合は、同じプログラムの版を選んだことを利用側で確認する。 [統合した親からの比較](BRANCH_MERGE.md#xxh32-の公開-api-での検証)

`section:"prior_summary"` では、基準版で保持され、候補で改訂または削除されたネイティブ例を一括実行する。公開関数の戻り値に加え、実行入口の終了コードと出力ファイルを旧版の入力・期待値で照合する。`prior_summary` に合格・不一致・判断不能・未実行の件数、`items` に合格以外の先頭 4 件までを返す。`section:"prior_examples"` は同じ対象を 20 件ずつ検証する。実行環境に適用できない旧例は `not_run`、異常終了などで結果を取得できない行は `inconclusive`。旧振る舞いの変化を意図して許可したかはレビュー担当が判断する。 [旧例の弱体化の再現](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CHANGE_REVIEW.md#基準版の例を候補で実行する)

`base_commit` を指定した同じ MCP 接続で `preservation`、`prior_summary`、`prior_examples` の旧例を再照会する場合は、`"reuse":true` を使える。同じ Git 基準と候補リビジョンでは、同じ例の比較が完了した合否を各版で最大 4,096 件保持し、`reused_native_examples` に再利用した基準版と候補版の件数を返す。C インポートを含む版と、異常終了・未実行の例は問い合わせのたびに検査する。候補を確定し直したとき、比較する Git コミットを変更したとき、新しい接続では再実行する。ツールチェーンやホストの状態を変えた場合は、`reuse` を省略して観測を取り直す。 [XXH32 の繰り返し照会](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CHANGE_REVIEW.md#旧例の概要から個別例を調べる)

両版を比較するとき、純粋な公開関数の直接例を基準版で完了し、候補で同じ入力、依存の差し替え、型と依存する全ノードを確認できれば、一回の観測を両版で使う。該当件数は `shared_function_examples`、個別例は `baseline_shared:true` で示す。この照合は `reuse` の指定や過去の接続の状態に依存しない。外部 C の実行と実行ファイルの例はそれぞれ元の版の順序で実行する。 [別の接続を使った比較](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CHANGE_REVIEW.md#同じ純粋関数の観測を両版で共有する)

承認済みコミットに純粋な関数の実行結果を保存した場合、`review` にその完全なコミット ID と `baseline_evidence` のファイル名を指定できる。確定版の生成元や候補が変わっていれば再実行する。 [承認の範囲と指定形式](PROTOCOL.md#承認済みの旧実行結果を引き継ぐ)

両版で同じ分岐契約が確認できる場合は、直接の保持例の `bool` 入力から実行する枝を求める。その枝が純粋で、処理と推移的な依存が同じ場合、`affected` と `preservation` の旧例の再実行から省き、`unchanged_dispatch_examples` に件数を示す。条件の改訂、依存の差し替え、C 入口や呼び出し元を介した例は通常の影響範囲から選ぶ。どちらかの版の対象関数が外部 C に依存する場合も、選ばれなかった枝からリンク時に初期化処理が入り得るため通常の影響範囲を使う。 [分岐だけを変えた測定](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CHANGE_REVIEW.md#実行する分岐で旧例を絞る)

`example_scope:"affected"` では、定義が同じでも構造上の影響を受ける基準版の保持例を含める。`example_scope.selected` は選んだ件数、`outside_impact` は今回の影響範囲に入らなかった基準版の保持例の件数。関数例は呼び出し・差し替えを含む参照から範囲を求め、実行ファイルの例には選択した入口やファイル読み取り制約の変更も反映する。追加した条件や保持対象外の例まで確認するには、別途 `verify` を使う。 [XXH32 の選択検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CHANGE_REVIEW.md#定義が同じ旧例を選んで実行する)

どちらかの版で外部 C に依存する動的ライブラリでは、一つの公開シンボルに影響する変更があれば、同じ成果物にある他の C 公開シンボルの保持例も実行する。ライブラリの初期化処理を共有するため、別の公開シンボルの実装が同じ場合でも読み込み時に影響し得る。この規則で追加した旧例の件数を `example_scope.shared_library_examples` または `preservation.shared_library_examples` に示す。 [ライブラリ全体で起こる初期化の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CHANGE_REVIEW.md#同じ動的ライブラリを読む公開入口)

`section:"prior_rules"` では、候補で改訂・削除された保持要求のうち、旧版の委譲、ファイル効果、読み取り上限の条件を候補で確認する。合格、違反、Hole や経路の追跡が未解決の状態、対象が変わって検査できない状態を返す。入力例の再実行は `prior_summary` を使う。

読み取り上限は、候補の実行入口でコード生成に使う制約から、引数別の上限と全体の累計が旧条件を守るかを計算する。たとえば、入口全体で 8 バイトまでという条件は、二つのパス引数の累計をそれぞれ 4 バイトまでにしても満たす。`read_limits` は調べた `total`、緩和された `widened`、入口や引数が対応しない `unavailable` の件数を返す。`items` には不合格と未確認を先に最大 4 件載せ、候補の範囲は `effective_max_bytes` または `unbounded:true` で示す。ここでの不合格は、宣言から生成される上限が広がったことを示す。実装がその量を実際に読み込むかは、独立した入力で確認する。 [読み取り上限の意味論](DESIGN.md#バイトバッファとファイル)

`prior_summary` と `prior_examples` で `compare_baseline: true` を指定すると、同じ旧例を基準版でも実行する。各行の `baseline` にその結果、`comparison` に両版の判定を返す。ネイティブ実行の関数 ID は各版のものを使う。基準版で合格し、候補で期待値に反した例が `regression`。`fails_in_both` は両版で不合格だった例で、同じ出力や原因を意味しない。`resolved` は候補で合格に変わった例、`passes_in_both` は両版で合格した例。実行できないか結果が判断不能だった場合は `baseline_unchecked` または `candidate_unchecked` になり、両方が該当する場合は候補を優先する。一括応答の `baseline_comparison` に分類別の総数が入り、最大 4 件の事例は回帰、未確認、両版の不合格、解消の順に表示する。旧条件の変更が依頼で許可されたかはレビューで判断する。

`section:"preservation"` は、旧 C 公開宣言、改訂・削除された旧構造条件、構造上の影響範囲に入る保持例の両版実行を一度に確認する。`preservation.status` は、旧宣言の削除や型変更、旧構造条件の違反、基準版で合格した旧例の不一致があれば `failed`。保持要求そのものの改訂、判断待ちの構造条件や Hole、両版で不合格の例、実行できなかった例などが残れば `needs_review`。`passed` は今回の範囲に該当する問題が観測されなかったことを表し、旧例が 0 件のときも返り得る。`items` には宣言、旧構造条件、旧例、保持要求の改訂から最大 2 件ずつを載せる。個別の続きは対応する照会で取得する。新規条件は `verify`、未記録の要求と外部利用側の動作は別の受け入れ検証で確認する。

### 失敗した編集の再開

通常の `apply` は失敗すると作業版を破棄する。大きな編集には `"draft":"keep"` を指定できる。編集処理の失敗なら失敗の直前までに適用した部分、型検査や実行検証の失敗なら検査直前の作業版を、その MCP 接続内だけに保持する。最初の診断に `draft.revision`、`draft.next_id`、今回の `draft.applied_edits` が入る。必要な場合は `nodes` に `draft:true` と個別の `ids` を渡して読む。既定の照会やビルドは確定版に対して行う。

通常の `apply` と `draft:"keep"` は1件以上の編集が必要。`plan_c_byte_pipeline` は通常の `apply` に単独で指定し、その回は `verify` を有効にしない。

同じリビジョンで `"draft":"resume"` を指定し、修正や残りの編集だけを送る。初回の `verify`、再利用、呼び出しや公開移行の条件をそのまま適用する。編集なしで再検証する場合は `edits:[]`。破棄する場合は同じリビジョンに `"draft":"discard","edits":[]` を送る。接続を閉じた場合も保留版は消える。検証付き履歴修復・統合、成果物を発行する `deliver`、一往復で終了する `mizume call` は通常の確定方式を使う。 [頻度表での再実行](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/HISTOGRAM_BENCHMARK.md#失敗した構築を差分だけで再開する)

stdio の初期化を行う MCP 2025-11-25 と、その形を共有する旧版を対象とする。[MCP ライフサイクル](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle)、[MCP ツール仕様](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)。

## 接続時に渡すツール定義

通常の `mizume mcp PROJECT` は `apply` に編集引数の完全なスキーマを掲載する。完全な定義では各 `op` と `kind` のフィールド集合と必須項目も検査できる。`deliver` では、同じ編集の型情報を必要なときに `describe` で取得する。維持管理で大きな構造編集が不要な場合は `mizume mcp --compact PROJECT` で編集名と外側の引数を取得できる。この接続の `describe {"tool":"deliver"}` は接続時に提示した縮約スキーマを返す。完全版が必要な場合は同じ要求に `"detail":"full"` を付ける。通常の接続と CLI の `describe` は既定で完全版を返す。どちらでも `"detail":"compact"` を明示できる。`describe` の `edit` は `edits` 配列の要素一件、`kind` は `node` の値一件の `inputSchema` と、そこから参照する `$defs` を返す。接続時に全スキーマが必要なクライアントには `mizume mcp --full PROJECT` がある。どの起動形式でも Kernel が引数と実行条件を検証し、`apply` と `deliver` は別のツールとして許可できる。 [MCP のツール定義](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)

### 型定義の生成と計測

編集・ノードと8ツールの引数は、Kernel が逆シリアライズする型から生成する。共通型は `$defs` で参照する。真偽値への整数の指定、整数幅の超過、`verify` で通常の検証と `api_case` を混ぜた要求は送信前に検査できる。対象 ID の存在や保持条件は Kernel が検査する。独立した Draft 2020-12 検証器で、既存の編集例795件と照会・型の境界を検査した。 [編集型と実エージェントの検査](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/agent-wire-schema/results.json)・[照会・検証の検査](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/agent-wire-schema/query-tools.json)

整数補完の `describe` 応答は、完全な `apply` の51,870バイトに対して941バイトだった。37種類の編集と47種類のノードを照合し、個別照会と完全版の型は一致した。Paeth を補完する Codex CLI の試行では、個別と完全の両方で、照会と補完の2回で同じ確定版とネイティブ成果物を得た。同一バイナリ・同一指示で応答だけを切り替えた各3回では、累積入力中央値は93,931→91,698、キャッシュを除く入力の中央値は12,011→12,596。バイナリと指示の異なる対照では累積入力中央値が増えた。12成果物を libpng の4,096入力と独立の全16,777,216入力で照合した。 [局所スキーマと二種類の対照](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/agent-wire-schema/targeted-describe.json)

接続時に渡す定義は `--compact` で小さくなる。Codex CLI がツールを呼ばず答える試行では、全スキーマと簡潔な方式の初回入力は18,677と18,685トークンだった。Codex はツール検索が利用できる場合にツール情報の読込みを遅延する。観測はその設計と整合し、個々のモデルリクエストの内容は未観測。定義や応答の通信量に加え、同じ成果物を確定するまでのエージェントの判断と往復も比較する。 [初回の通信量](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/mcp-catalog-protocol.json)・[Codex の接続試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/mcp-catalog-codex.json)・[Codex の機能定義](https://github.com/openai/codex/blob/main/codex-rs/features/src/lib.rs)

当時のスキーマ検査には Python の `jsonschema` を用いた。Claude Code 2.1.330 では接続を確認し、上記の編集試行は Codex CLI 0.171.0-alpha.13 系で行った。 [比較評価](EVALUATION.md)

当時の再現コードを参照する。 [mcp_catalog](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/agents/mcp_catalog.py)・[mcp_wire_schema](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/agents/mcp_wire_schema.py)
