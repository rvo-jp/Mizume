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
| `overview` | リビジョン、入口、次の割当 ID、モジュール・トップレベル関数・要求の一覧を取得する。`module` にモジュール ID を指定すると所属関数を返す。`names` に関数名を最大 32 個指定すると、完全一致する関数だけを返す。 [公開インターフェースの照会](PUBLIC_INTERFACES.md) |
| `nodes` | ID で指定したノードを最大 32 件読み取る。`subtree`・`subtrees` は関数やブロックの包含ノードを取得する。大きな関数は `subtree_limit` で一度に取得する件数を増やせる。`incoming_to` は包含元、呼び出し元、変数参照元、要求リンクを取得する。 |
| `describe` | `{}` でノード一覧、`{"edit":"complete_integer_holes"}` で編集一件、`{"kind":"i32"}` でノード一種、`{"tool":"apply"}` でツールの入力スキーマ、`detail:"full"` で完全版を取得する。 `field` で [編集やノードの一項目](#ノードと編集の項目を調べる)を選べる。`reference` は [参照文書の一節](#参照文書の一節を読む)を返す。ノードの意味は [SPG ノード](NODES.md) を参照。 |
| `alias_c_export` | 指定した保存例に一意に合う C 公開入口を選び、同じ関数・宣言で別名を追加する。保存条件を実行してから確定し、他候補の結果が不明または複数の一致があれば保留する。 [入力と検証条件](PUBLIC_INTERFACES.md#保存例で-c-の別名を選んで確定する) |
| `inspect_c_header` | 外部 C ヘッダーの指定した関数から型を取得する。バイト長や資源との対応を決めたら、`import_c_header` 編集で型と引数順を生成・照合できる。同じ編集の `wrapper` で型付きの公開関数も作れる。 [指定方法](C_CONTRACTS.md#外部の-c-ヘッダーから宣言を作る) |
| `apply` | 基準リビジョンに対して最大 256 件の編集を一度に検証・確定する。同じ MCP 接続内で失敗した作業版を保持し、修正分だけ送って再開できる。C ABI の固定引数付き入口は既存シンボルから一操作で生成できる。 [失敗した編集の再開](#失敗した編集の再開)・[C ABI の指定形式](C_INTEROP.md#c-公開関数の固定引数付き入口) |
| `build` | 確定版をプロジェクトディレクトリ内の新しいファイル名にビルドする。C 公開宣言を持つ SPG からは動的ライブラリ（`dylib`）、静的アーカイブ（`static_archive`）、`object`、`c_header` を生成できる。外部 C 関数の実装を照合するヘッダーは `c_import_header`。 [C 宣言からのヘッダー生成](C_CONTRACTS.md#c-および-c-向けヘッダーを生成する) |
| `verify` | 保存済みの自動受け入れ条件を確定版で実行する。詳細照会の `checks` は実行入口、`function_checks` は公開関数、`structural` は保存した構造条件の検証結果。一意な修復候補があれば次の操作を `suggested_call` で取得できる。 [検証と診断](VERIFICATION.md#保存した条件を実行する)・[修復の適用条件](RECOVERY.md#一意な修正の検証付き適用) |
| `review` | 基準スナップショットと確定版を比べ、変更・影響を受ける要求と公開境界、静的検査で残った課題を取得する。 [変更範囲と検証状況](CHANGE_REVIEW.md#変更範囲と検証状況を確認する) |
| `deliver` | 最後の一括編集を検証して確定し、検証済みの成果物を発行する。 [成果物の種別と発行条件](DELIVERY.md#通常の発行と再試行) |
| `recover` | Git HEAD と一致する SPG で公開関数や C 宣言の保持例、または直接保持した戻り値の同値条件が失敗した場合に、一意な修復を検証して確定する。 [探索・確定条件](RECOVERY.md#git-履歴から参照版を選んで回帰を直す) |

一覧は ID 昇順で、包含部分木は既定で最大 64 件、ルートや参照元は最大 20 件ずつ返す。先頭の照会では `after` を省略する。`next_after` が整数なら次の照会の `after` に渡し、`null` なら終了する。`after:null` には終端を示す診断を返す。複数回の問い合わせを合わせて扱うときは、応答の `revision` が一致することを確認する。

MCP の入力スキーマは、指定した成果物に必要なファイル名の接尾辞を示す。動的ライブラリの接尾辞は [対象環境ごとの命名](NATIVE_LINKS.md#動的ライブラリとオブジェクトを生成する) を参照。静的アーカイブは `.a`、オブジェクトは `.o`、C ヘッダーは `.h`。 `build` に `revision` を指定すると、接続の確定版がそのリビジョンに一致する場合に生成する。`overview` の `snapshot_sha256` も渡すと、同じ番号を持つ別の版を区別できる。発行した `.a` に付ける C ヘッダーを別の工程で生成する場合は、発行時の版を指定する。

## ノードと構造を照会する

`nodes` で要求の保存条件を調べるときは `file_sizes_only: true` を指定できる。ID 指定・部分木・参照元の本文すべてで、ファイル条件に `file_sizes.setup` と `file_sizes.expect` が付き、各ファイル名にバイト数が対応する。0 は空ファイル、期待値の `null` はファイルの不存在を表す。関数例で `byte_view` の入力を持つ位置には `{"byte_count":数値}` を返す。ほかの引数と戻り値の期待値は通常どおり取得できる。必要ならサイズ指定を外した `nodes` で内容を取得する。同じバイト列を新しい関数例に使う場合は、`apply` の [`derive_example`](VERIFICATION.md#保存済み入力を再利用して関数例を追加する) で要求 ID と 0 始まりの入力位置を指定できる。

`subtrees` に `{root, after?, max_depth?, matching?}` を最大 8 個指定すると、同じ確定リビジョンの部分木と、任意の `incoming_to` の参照元を一度に取得できる。各ルートの結果と `next_after` は指定順で返す。トップレベルの `after` は、同時に指定した参照元の続きに使う。既定では 64 件の枠をルート数で等分し、端数を切り捨てる。`subtree` または `subtrees` と併せて、ルート数から 128 までの `subtree_limit` を指定できる。明示した枠は、残りノードが少ない部分木から配分し、余った分を残りの部分木に回す。

`subtree` と併せて `max_depth` を指定するか、`subtrees` の各要素に `max_depth` を指定すると、その深さまでの包含ノードを取得する。ルートは深さ 0。関数を深さ 2 で取得すると、本体直下の宣言や分岐の ID が分かる。関係するブロックを別のルートとして掘り下げられる。値の範囲は 0 から 128。ページ送りでは同じルートと深さを指定する。

`matching` に `{"name":"digits"}` または `{"literal":9}` を指定すると、部分木から宣言名またはリテラルが完全一致するノードを取得する。リテラルは `i32` と真偽値に対応し、初期化式などへの参照 ID は照合対象から外れる。各結果の `parent` には部分木内で直近の包含親の `{id, node}` が付き、ルート自身の親は `null` になる。`max_depth` と組み合わせられ、ページ送りでは同じルート、深さ、照合条件を使う。

`incoming_kind:"requirement"` を加えると、要求からの参照に絞ってからページを区切る。`call` や `c_export` も指定できる。`binding` にはバッファの借用や切り詰めが含まれ、共有アーカイブへの参照などは `reference` で返る。一つの参照元から複数の辺がある場合は、専用の種類、包含、汎用の参照の順で優先する。続きの取得では同じ種類と `next_after` を指定する。

`incoming_to` と併せて `incoming_context: true` を指定すると、そのページの各参照元に `node` と `parent` が付く。`node` は参照元の SPG ノード、`parent` は直近の包含親の `{id, node}`。包含親のない参照元では `parent` は `null`。局所変数の読取りを含む比較式などを、参照元の ID から個別に再取得せずに確認できる。

`overview` に `include_nodes: true` を指定すると、現在のページのルートと包含子孫を ID ごとの `nodes` マップで一括取得できる。関数名やモジュールで絞り込むと表示された関数が起点になる。呼び出し先や要求から実装への参照はたどらない。マップの非整形 JSON が 12 KiB を超えると、ルート一覧に `nodes_omitted: "byte_limit"` を添える。残りのバイト数に収まる部分木があれば、`partial.roots` にそのルート ID を、`partial.nodes` に当該部分木の全ノードを返す。ページの ID 順に各ルートを試し、収まらない部分木を飛ばして後続を調べる。未収録の関数は名前で絞るか `nodes` の部分木照会で取得する。

`overview` に `include_node_guide: true` を指定すると、`node_guide` に `describe` と同じノードの型とフィールドの説明が付く。初めて扱う種類のノードを作る際に、リビジョンと説明を一度に取得できる。

`overview.names` はモジュールに所属する関数も返し、`module` と組み合わせるとそのモジュール内に限定する。所属関数の要約には `module` と `exported` が付く。本文を取得しない名前照会では、戻り値の型に加え、`parameters` に引数名と型を宣言順で返す。引数情報は 1 ページあたり合計 2 KiB 以内とし、収まらない関数では引数の件数を返す。詳細が必要なら、得られた関数 ID を使って `nodes` で対象を絞る。

`overview` に `{"view":"result_completion","module":"ledger"}` を指定すると、保存した制約で公開関数の結果 Hole を補完できるか分かる。`candidate` はリビジョンとスナップショットを固定した `candidate_call` を返す。その引数を `apply` に渡すと、補完した版の保存条件を検証して確定する。`blocked` は不足や不一致のある関数を返し、`next_after` で続きが取得できる。`no_result_holes` は公開関数の戻り式に直接の Hole がない状態。照会はソルバーやプログラムを起動せず、確定版を書き換えない。 [結果の補完](COMPLETION.md#固定した等式から戻り式を作る)

## 編集を一括で送る

`apply` に `revision` と `edits` を送る。編集の形は JSON Lines のセッションと共通。[基本操作](SESSION.md#基本操作)のほか、[`extract_parameter`](EDITING.md#定数からの引数抽出)、[`introduce_variant`](EDITING.md#公開関数の互換性を保つ引数化)、[`repair_literal`](RECOVERY.md#戻り値の失敗から整数定数の修正候補を求める)も指定できる。通常の挿入ノードには、`overview` の `next_id` から順に ID が割り当てられる。同じ一括編集の中で、後から挿入するノードも参照できる。成功応答には新しいリビジョンと `inserted` の編集番号・割当 ID が返る。

| 編集したいこと | 操作 |
| --- | --- |
| モジュールの関数を公開する。挿入と同時に指定できる | [`export_function`](MODULES.md#モジュールへ公開関数を加える) |
| 既存の公開入口を残して呼び出しを移す | [`introduce_variant`](EDITING.md#公開関数の互換性を保つ引数化)・[`pack_parameters`](EDITING.md#連続する引数をレコードにまとめる) |
| 既存の呼び出し全体に引数の定数条件を課す | `overview.names` で関数 ID を確認し、[`apply.call_policy`](EDITING.md#呼び出し時の引数条件) を指定する |
| 移行後に旧入口の利用を制限し、違反を修復する | [`forbid_calls`・`enforce_call_scope`](EDITING.md#モジュール内の旧関数の直接呼び出しを制限する)・[`enforce_call_contracts`](EDITING.md#保持した呼び出し条件をまとめて修復する) |

リビジョンが分かる場合、名前と値を受け付ける操作では操作前の対象 ID の照会を省ける。 [名前と値で指定する移行](EDITING.md#公開関数の互換性を保つ引数化)

保持した要求は `overview.roots` の `retained: true` で探せる。初回に入口の Hole と要求を一緒に確定し、実装セッションではその入口を完成させる。意図的な仕様改訂には要求 ID を指定した `{"op":"set_requirement_retained","id":6,"retained":false}` を使う。 [保持と改訂の意味](DESIGN.md#編集と永続化)

`apply` に `verify: true` を加えると、作業版に保存した実行可能な受け入れ条件をすべてネイティブ実行で検証し、合格時に確定する。応答の `verified_requirements` は合格した要求 ID の一覧。条件が 0 件なら `no_executable_requirements`、不合格なら要求 ID 付きの `acceptance_failed` または `function_example_failed` を返す。同じセッションで直近の実行結果を再利用する場合は `reuse: true` を加える。関数例と実行ファイルの再利用件数を、それぞれ `reused_function_checks` と `reused_executable_checks` に返す。不合格の診断では `acceptance.expected_exit_code` と `acceptance.actual`（`exited` と実際のコード、`timed_out`、または `terminated`）を確認できる。ファイル条件の不一致があれば `acceptance.failed_files` に該当名が入る。手動確認の要求は実行件数に含まれない。

## 失敗した編集の再開

個別の編集失敗は 0 始まりの `diagnostics[].edit` を、構造・型検査の失敗は該当するノード ID を返す。応答には JSON を含む MCP テキストコンテンツを使う。対話的な作業版と Hole 候補の問い合わせは JSON Lines API から利用できる。

通常の `apply` は失敗すると作業版を破棄する。大きな編集には `"draft":"keep"` を指定できる。編集処理の失敗なら失敗の直前までに適用した部分、型検査や実行検証の失敗なら検査直前の作業版を、その MCP 接続内だけに保持する。最初の診断に `draft.revision`、`draft.next_id`、今回の `draft.applied_edits` が入る。必要な場合は `nodes` に `draft:true` と個別の `ids` を渡して読む。既定の照会やビルドは確定版に対して行う。

通常の `apply` と `draft:"keep"` は1件以上の編集が必要。C の処理順を改訂する操作には [専用の適用条件](C_CONTRACTS.md#公開した一つの-c-入口の処理範囲を改訂する) がある。

同じリビジョンで `"draft":"resume"` を指定し、修正や残りの編集だけを送る。初回の `verify`、再利用、呼び出しや公開移行の条件をそのまま適用する。編集なしで再検証する場合は `edits:[]`。破棄する場合は同じリビジョンに `"draft":"discard","edits":[]` を送る。接続を閉じた場合も保留版は消える。検証付き履歴修復・統合、成果物を発行する `deliver`、一往復で終了する `mizume call` は通常の確定方式を使う。 [頻度表での再実行](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/HISTOGRAM_BENCHMARK.md#失敗した構築を差分だけで再開する)

stdio の初期化を行う MCP 2025-11-25 と、その形を共有する旧版を対象とする。[MCP ライフサイクル](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle)、[MCP ツール仕様](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)。

## 接続時に渡すツール定義

通常の `mizume mcp PROJECT` と `mizume tools` は、`apply` と `deliver` に編集名と外側の引数を掲載する。個別の編集やノードを選んだら、`describe {"edit":"complete_pinned_result"}` や `describe {"kind":"function"}` で、その定義と参照先の型を取得できる。ツール単位の `describe` は接続時のスキーマを返し、`detail:"full"` または `detail:"compact"` を指定すると、その形式を取得できる。接続時にクライアントが編集の各フィールドまで検査する場合は `mizume mcp --full PROJECT` または `mizume tools --full` を使う。縮約版は起動引数 `--compact` でも選べる。Kernel はどちらの形式でも同じ引数と実行条件を検証し、クライアントは `apply` と `deliver` を個別に許可できる。 [MCP のツール定義](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)

編集・ノードと8ツールの引数は、Kernel が逆シリアライズする型から生成する。共通型は `$defs` で参照する。真偽値への整数の指定、整数幅の超過、`verify` で通常の検証と `api_case` を混ぜた要求は送信前に検査できる。対象 ID の存在や保持条件は Kernel が検査する。

### ノードと編集の項目を調べる

`describe {"kind":"fold_file","field":["output","rejected_state"]}` のように、`kind` または `edit` と一つ以上のフィールド名を順に指定する。返る `fieldSchema` はその値のスキーマと、そこで参照する定義を含む。ほかの項目との組合せを確認する場合は `field` を省略して `inputSchema` を取得する。

空の配列や未定義の項目には `unknown_schema_field` を返す。配列の要素や複数の形に分かれる項目の内部を指定した場合も同じ診断を返す。その項目までを指定して内容を確認する。`field` に `null`、配列以外の値、または文字列以外を含む配列を送ると `invalid_arguments` を返す。

### 参照文書の一節を読む

`reference` にリンク先を文字列で指定する。例えば `describe {"reference":"FILE_FOLDS.md#固定幅のブロックを借りる"}` は、その見出しから次の見出しの手前までを `markdown` に返す。同じ文書内の `#見出し` を指定する場合は元のファイル名を付け、`#` 以降はリンクに記載された文字列を使う。下位節があれば、その照会先を `subsections` に返す。ファイル名だけを指定すると、見出しと次の照会に渡せる `reference` の一覧を `sections` に返す。処理系のビルドに含まれる `docs/reference/` の文書を使える。外部リンクや作業ディレクトリのファイルはこの照会の対象外。`reference` 以外の項目を同時に送るか、値が文字列以外なら `invalid_arguments` を返す。ファイル名が見つからないと `unknown_reference`、節が見つからないと `unknown_reference_section` を返す。
