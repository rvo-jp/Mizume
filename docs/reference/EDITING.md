# 構造編集と互換変更
<!-- authority: agent -->

実装済みの関数、呼び出し関係、公開入口を変更するための操作。[依存モジュールの取り込み](MODULES.md) と [未完成の実装の補完](COMPLETION.md) も参照。

## 定数からの引数抽出

`{"op":"extract_parameter","function":3,"literal":1,"name":"weight"}` は、指定関数に含まれる `i32`・`bool`・`size` のいずれかの定数 1 個を引数にする。Kernel は型をその定数から取り、引数を末尾に追加し、元の定数 ID を新しい引数の読み取りに置き換える。同じ関数 ID を指すすべての呼び出し（再帰を含む）に従来値を追加する。各呼び出しの既存引数と評価順、他の同値の定数、関数・呼び出し・要求の ID は維持する。新しい呼び出しでは別の値を選べる。

両方の引数化操作で、`literal` にはノード ID または `{"value":3}`、`{"value":true}`、`{"value":{"size":3}}` のような型付きの値を指定できる。値を指定すると Kernel が対象関数内の包含ノードを照合する。整数 1、真偽値 true、`{"size":1}` は区別する。呼び出し先や別の関数にある同値の定数は範囲外になる。候補が 1 個ならその ID を指定した場合と同じ編集になる。0 個では `literal_not_found`、複数では `ambiguous_literal` と最初に見つけた 2 個の `literal_candidate` 診断を返し、作業版を保持する。各候補の `node` が定数 ID。`nodes` の `subtree` と `matching.literal` で全候補をページ順に取得できる。

操作には構造・型検査を通る作業版が必要。実行入口とモジュールの公開関数は `external_signature` で返す。その移行には外部契約についての判断が必要になる。関数外の定数は `literal_outside_function`、定数以外の式は `expected_literal` で返す。操作の前提が満たされなければ作業版は変化しない。

JSON Lines では `begin` の後に使用し、`parameter` と `updated_calls` を返す。MCP の `apply` と `deliver` の編集配列でも利用でき、応答の `refactorings` にこの 2 フィールドと編集位置 `edit` が入る。MCP の `apply` に `verify:true` を指定すると、確定前に保存済みの実行条件を検証する。新規 ID は引数と更新した各呼び出しで消費する。現実装はグラフ全体を検査・走査する。応答件数は呼び出し数によらず抽出操作あたり 1 件。

## 入口の引数を対象の呼び出しまで渡す

`propagate_parameter` は、既存の仮引数を指定した入口から一つの対象関数へ渡す。入口を `sources` の関数 ID・仮引数 ID、対象を `target` と `target_parameter` に指定する。全て同じ `i32`・`bool`・`size` のいずれかを使う。

```json
{"op":"propagate_parameter","sources":[{"function":101,"parameter":91}],"target":42,"target_parameter":38,"name":"limit","previous":7}
```

Kernel は入口と対象を結ぶ直接呼び出しをたどる。途中の非公開関数に `name` の仮引数を追加し、再帰を含む中継呼び出しで渡す。共有の中継関数を対象外から呼ぶ箇所には `previous` を追加し、途中の署名の変更に追従させる。対象外から対象関数を直接呼ぶ既存の引数は保持する。別の指定入口を通る場合は、その入口の仮引数が値の出所になる。対象関数に到達したところまでを変更する。

対象となる呼び出しの従来引数は、指定した `previous` と同じリテラルである必要がある。異なる式・値、途中の未指定の公開境界、引数の型や名前の衝突には診断を返し、一括編集を確定しない。応答の `propagated_parameter` に追加仮引数、転送、中継先へ従来値を渡した箇所、対象呼び出しの件数を載せる。保存前に既存の要求も照合するには `verify:true`、承認済みの公開条件を引き継ぐには `deliver` を組み合わせる。 [規模別のネイティブ照合](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/CONFIGURATION_SCOPE.md#共有される呼び出し経路を一括で変更する)

同じ入口と対象を後の変更にも適用するには、`retain_parameter_flow` に要求文を指定する。Kernel は対象と入口の仮引数、範囲外の従来値を保持条件にする。保持要求の `targets` は対象関数一つ、`parameter_flow` は `sources`、`target_parameter`、`previous` を持つ。中継の仮引数、引数の順序、関数の内部構成は、各経路から同じ値が渡る限り変更できる。

保持条件は、追加された対象呼び出しと共有中継への経路も検査する。選んだ仮引数の読み取りと、範囲外から中継へ渡す指定リテラルは、読み取りだけで使われる局所変数を経由しても値の由来をたどる。局所変数が代入先や配列操作の状態値の受け取り先などに使われ、由来を確定できない場合は診断を返す。予期しない値や、未指定の公開境界が途中に現れた場合は `parameter_flow_violation` を返す。承認済みの発行では、新版が条件自体を削除していても旧条件を照合する。

後続の編集で従来値を渡す呼び出しや新しい非公開の中継を追加する場合、同じバッチに `{"op":"enforce_parameter_flow","requirement":312}` を追加できる。確定版と同じ保持条件の下で、既に受け取っている値を特定し、新しく必要になった経路には仮引数と呼び出し側の引数を追加する。対象への引数に型付きの Hole を置くと、Kernel が条件に合う値を補う。値を指定済みの引数は、保持した従来値と一致する場合だけ置き換える。既存中継で値の出所が判定できない場合、別の値・式や未指定の公開境界がある場合は診断を返す。

`{"op":"enforce_parameter_flows"}` を関連する構造編集の後に置くと、Kernel が作業版を検査し、違反している引数伝播条件を特定する。確定版から変更されていない条件をまとめて適用する。必要な中継の仮引数を用意してから、各条件で使う引数を一緒に決める。同じ対象引数に適用される条件は、経路が許せば新しい中継の仮引数も共有する。実際に構造を変えた条件と修正件数が `parameter_flow_repairs` に入る。複数条件に共通する編集は一件として数える。作業版または確定版からの遷移に検査エラーが残る場合は診断を返し、この操作による修正は一件も作業版に残らない。引数伝播条件の失敗には対象の条件 ID も入る。

既存の中継を呼び出す引数にも型付きの Hole を置ける。対象で実際に使う値をさかのぼり、確定版でその値を運ぶと確認済みの仮引数に対して補完する。条件の対象内からは伝播する値を渡し、対象外からは保存済みの従来値を渡す。`forwarded_calls` と `fallback_calls` は、この補完も数える。 [Git 統合で参照する版](BRANCH_MERGE.md#自動統合する条件)

異なる関数を対象とする条件でも、同じ引数を使う場合は候補を照合する。Hole、直接対象に渡す従来値、新しい中継のために生成する転送引数をまとめて扱う。別の指定入口が途中で値の出所になる場合も、その上流で保持条件が求める中継経路を確認する。値が対象まで届かず、別の保持条件も引数の補完を求めていない場合は、値の明示を求める。探索の上限に達した場合は `argument_hole_search_exhausted` と判断が必要な引数または中継を返す。候補が全条件の構造検査を通ったときだけ補完結果を作業版に置く。保存した実行条件は `verify:true` または Git 統合時に検査する。

## 呼び出し時の引数条件

ライブラリの変更でも、JSON Lines の `commit` または MCP の `apply`・`deliver` に `call_policy` を付けると、Kernel が型・構造の検証後、保存前に呼び出し箇所を照合する。例えば下の条件は、関数 4 の第 2 引数について、関数 12 内からの呼び出しは -2、その他のすべての呼び出しは 3 を直接渡すことを要求する。

```json
{"function":4,"argument":1,"value":3,"exceptions":[{"caller":12,"value":-2}]}
```

`function` と `caller` は関数 ID、`argument` は変更後の 0 始まりの引数位置。`value` はその引数と同じ型の `i32`・`bool`・`size` の値。例外を省略すると全件に共通の値を使う。例外は実際に呼び出す関数を最大 32 個指定でき、同じ呼び出し元からの全箇所に適用する。

Kernel は変更前・変更後のグラフで対象関数への全呼び出しを列挙し、呼び出し ID と所属関数 ID の組が一致することを確認する。変更前に対象が 0 件なら `no_prior_calls`、呼び出しの追加・削除・所属変更は `call_sites_changed`。指定位置の定数値が違えば `call_literal_mismatch`、変数の読み取り、Hole、その他の式なら `call_literal_unknown`。失敗した引数条件では `call_policy_failed` に総検査数・不合格数が付き、最大 8 件の反例に引数ノード、呼び出し、所属関数の ID が付く。成功応答の `checked_calls` は照合した呼び出し件数。失敗した MCP 編集は全体を破棄し、JSON Lines の失敗は修正可能な作業版を保持する。

条件はその確定操作にだけ適用する。呼び出しの実行回数、分岐の到達可能性、他の引数の値、関数の結果や副作用は別途検証する。現在は両グラフを走査するため処理系の仕事はグラフ規模に応じて増える。

## 特定の呼び出し元の引数を変更する

`{"op":"change_call_argument","caller":"route_0199","callee":"fee","parameter":"delta","from":3,"to":-2}` は、その呼び出し元に含まれる直接呼び出しで、指定仮引数に渡す定数を一括変更する。関数はプロジェクト全体で一意な名前または安定 ID、仮引数は呼び出し先の宣言内で一意な名前または安定 ID で選ぶ。名前が重複すると `ambiguous_name` と候補 2 件を返す。再帰呼び出しも含む。到達可能性に関係なく、指定関数に含まれる呼び出しを照合する。

全対象が `from` と同じ型・値の直接定数で、`to` が同型の別の値のときに変更する。対象がない、別の値や計算式を渡す呼び出しが混在する、保存した委譲条件に反する場合は作業版を保持する。引数ノードの ID を保ち、ほかの引数・関数・呼び出し方針を維持する。現在は操作前後にグラフの構造を検証する。名前の検索もグラフ規模に依存する。実行条件は MCP の `verify:true` で確定前に照合できる。

JSON Lines の作業版と MCP・シェルの `apply`・`deliver` で利用できる。JSON Lines は解決した `caller`、`callee`、`parameter` と対象件数 `updated_calls` を返す。MCP・シェルは同じ値と編集位置を `refactorings` に含める。バッチ後のグラフ全体に既定値と例外の条件を課す場合は確定条件 `call_policy` を併用できる。

## 非公開関数の仮引数を並べ替える

`{"op":"reorder_parameters","function":17,"order":[19,18]}` は、関数 17 の既存の仮引数 ID を一度ずつ指定して宣言順を変える。実引数の評価順と渡し先、各式と呼び出しの ID を保持する。位置指定で保存された呼び出しは、そのときの対応を仮引数 ID による束縛に変える。すでに束縛された呼び出しのノードは、後続の並べ替えでも同じ内容を保つ。`refactorings` の `bound_legacy_calls` はこの編集で変換した呼び出し数。

CLI の入口、公開関数、C ABI、候補ファイルの発行検査や保存例の置換先として位置引数を受け取る関数には互換性の判断が要る。位置で保存されたファイル作用の条件を移動する場合も Kernel が編集を拒否する。構造トランザクションでは通常の型・参照・保存条件を検査し、`apply` の `verify:true` または `deliver` で既存の実行条件も照合できる。 [呼び出しの評価と束縛](DESIGN.md#初期意味論)

## 公開関数の互換性を保つ引数化

`introduce_variant` は、モジュールが公開している関数内の `i32`・`bool`・`size` の定数を引数に取る新しい関数を同じモジュールに公開する。既存関数の ID・名前・仮引数の ID と型・戻り値型・公開状態・入口指定を保持する。旧関数は元の引数と定数を渡して新関数に委譲する。

```json
{"op":"introduce_variant","function":{"module":"rates","name":"fee"},"literal":{"value":3},"name":"delta","variant":"fee_with_delta","caller_modules":["routes"]}
```

`function` は既存の関数 ID、またはモジュールと関数名の組。モジュールの指定には ID と完全一致する表示名が使える。名前解決はその編集時点の作業版で行い、対象関数を選んだモジュールの全所属関数から探す。該当しなければ `name_not_found`、同じ範囲に同名が複数あれば `ambiguous_name` と 2 件の `name_candidate` を返す。入力した名前と ID が同じ呼び出し側モジュールを重複指定しても拒否する。参照と保存形式は従来どおり安定 ID を使う。

`literal` は対象関数内の定数を選ぶ。`name` は追加引数名、`variant` は同じモジュールで未使用の関数名。`caller_modules` は直接移行する呼び出し元モジュールを列挙する。空なら既存クライアントをすべて旧関数経由に保つ。指定モジュールの各呼び出しは ID と既存引数の順序を保ち、新関数に従来の定数も渡す。選択範囲外のモジュールとトップレベルからの呼び出しは旧関数を呼び続ける。再帰呼び出しにも元の所属モジュールによる同じ選択規則が適用される。自動移行した呼び出しは常に従来値を渡す。

元の本体と式の ID は新関数の実装が引き継ぐ。元の仮引数を読んでいた式を新関数の同型の仮引数へ結び直す。対象の定数 ID は追加引数の読み取りになる。要求ノードや既存の要求リンクは保持する。JSON Lines と MCP の一括編集で使用でき、結果に新関数の `variant`、追加引数の `parameter`、選択範囲で移行した元の呼び出し数 `updated_calls` を返す。旧関数内に新設する委譲呼び出しはこの件数から除く。

構造・型の整った作業版が必要。非公開関数、名前の衝突、重複・不存在のモジュール、関数外の定数、ID 枯渇などで失敗した場合は作業版を保持する。現実装は一時コピーで変更と検証を終えてから作業版を交換する。扱う公開境界は同一 SPG のモジュールであり、外部 ABI・機械語の性能・スタック使用量の互換性には追加の検証が必要となる。

## 公開移行の確定時検証

MCP またはシェルの `apply`・`deliver` で唯一の編集が `introduce_variant` なら、Kernel は確定前に基準リビジョンと最終作業版を比較する。複数の編集をまとめる場合は、`apply`・`deliver` または JSON Lines の `commit` に `public_migration` を指定すると同じ検査を行う。値には `introduce_variant` の `function`、`literal`、`name`、`variant`、`caller_modules` を指定する。この確定条件の名前と定数は基準リビジョンで解決する。

検査は元の全ノードを走査する。旧関数の名前・型・仮引数 ID とエクスポートを保ち、旧関数が元の引数を順番どおりに読み、指定定数とともに新関数へ直接渡すことを照合する。新関数は元の本体・結果式を引き継ぎ、追加引数と元の仮引数の読み取りを結び直す。移行対象の呼び出しは元の引数 ID を保ち、選択範囲外の呼び出しは元のノードと一致する必要がある。残りの既存ノード、要求、入口、追加されたノードも照合する。この条件は一つの引数化に対応する厳密な構造差分で、同等の振る舞いを別の実装で表した場合や、無関係な編集を同時に加えた場合にも拒否する。

成功時の `verified_migration` は基準リビジョン、旧・新関数 ID、型付きの既定値、移行した呼び出し数、保持した元の呼び出し数、照合した基準ノード数を返す。同じ応答の `revision` が結果のリビジョン。食い違いがあれば確定を拒否し、最初の相違箇所を構造診断で返す。JSON Lines の作業版では修正して再試行でき、MCP の一括編集はロールバックする。検証の有効範囲はこのリビジョン間の変更で、後続リビジョンでの互換性は改めて検証する。

## 連続する引数をレコードにまとめる

`pack_parameters` は、既存公開関数の連続する二つ以上の所有値の引数を、同じモジュールに新設する関数のレコード引数にまとめる。`pack.start` は旧宣言の 0 始まりの位置。`pack.fields` は、それ以降の引数に対応する既存レコードの全フィールドを、旧引数順に一度ずつ指定する。型が一致し、`name` が新しい署名で一意である必要がある。借用フィールドを持つレコードを指定すると `invalid_parameter_pack` を返す。まとめる範囲外にある借用元は、新しい署名の対応する位置に結び直す。

レコードの各フィールドの名前と型が元の仮引数と一致する場合、`pack.fields` を省略できる。Kernel はレコードのフィールド数から対象範囲を決め、名前と型が両方一致するフィールドを対応付ける。該当しない仮引数は `no_matching_pack_field` に ID を返す。改名も含める場合はフィールド ID を明示する。保持要求には解決したフィールド ID が保存される。

```json
{"op":"pack_parameters","function":{"module":"codec","name":"header_field"},
 "variant":"header_field_with_spec","name":"spec",
 "pack":{"start":1,"record":40,"fields":[41,42,43,44]},
 "caller_modules":["image"],"inherit_examples":true,
 "retain_delegation":"旧公開入口は従来の引数を対応するフィールドへ渡す"}
```

新関数が旧本体と結果式を引き継ぎ、元の仮引数の読み取りを対応するフィールドに結び付ける。旧公開関数は元の署名と ID でレコードを渡す入口になり、旧 C 公開宣言も同じ関数を指す。指定モジュールからの直接呼び出しは ID と引数式の評価順を維持しながら移行する。範囲外の呼び出しは旧入口を使う。`inherit_examples:true` を指定すると、旧関数を直接呼ぶ保持例の入力をレコード形式に変換し、元の期待値と出力条件を新関数で検証できる。

`retain_delegation` を指定すると、`delegation:{"function":新関数ID,"pack":対応表}` の保持要求を作る。後続版でも、旧入口が各仮引数を指定したフィールドに渡すことを確認する。モジュールを移行した後も旧入口の利用を制限する場合は `forbid_calls` を指定する。JSON Lines の作業版と MCP の `apply`・`deliver` の編集で使え、`refactorings` に `legacy`、`variant`、`parameter`、`updated_calls`、指定した場合は `requirement` と `inherited_examples` を返す。`apply` の `verify:true` で旧・新の保存例を確定前に実行する。 [引数の評価順の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_records.py)

## モジュール内の旧関数の直接呼び出しを制限する

`requirement.forbid_calls` は、`targets` の関数への直接呼び出しを、`modules` に属する呼び出し元で禁止する。例外として許す関数は `except_callers` に ID を列挙する。例外は指定モジュールの所属関数を選ぶ。その関数が現時点でまだ旧 API を呼んでいなくても、先に例外を承認できる。

```json
{"kind":"requirement","statement":"画像モジュールはレコードを受け取る API を使う",
 "targets":[17],"forbid_calls":{"modules":[51],"except_callers":[58]},"retained":true}
```

同じ名前を持つ別関数は安定 ID で区別する。照合するのは宣言したモジュールの現在の所属関数にある直接呼び出し。関数が別モジュールのヘルパーを介して到達する先は、別の条件で検査する。`check` と通常の確定時に照合し、違反は `forbidden_call` に件数と要求 ID、`forbidden_call_site` に呼び出しと所属関数の ID を返す。`verify` は成立した要求を `structural` に含める。

旧版の指定を外したり緩めたりした場合も、`review` の `prior_rules` と `deliver` の `preserve_from` は旧条件を候補で照合する。承認した例外で旧条件を改訂する場合は `plan_from` と `revise_requirements` を使う。互いに独立した変更で保存条件と禁止される呼び出しが生じ、統合後に両方が存在する場合も、意味構造の検証で統合を止める。 [発行時の例外](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_call_scope.py)・[統合の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_branch_merge.py)

`{"op":"enforce_call_scope","requirement":61}` は、保持要求61に反する直接呼び出しを、確定版にある旧関数の委譲契約を使って書き換える。現在の作業版でも旧入口が同じ契約に従っていることを確認する。既定値の追加、固定位置への値、結果の投影、レコード化に対応する。元の引数式と評価順を保ち、例外の呼び出しは保持する。

制限を追加する編集と同じ `apply`、または拒否された変更を保持した作業版の `draft:"resume"` で使える。元の入口の確定済み委譲を確認できないときは `no_equivalent_scope_repair` を返す。候補全体の構造と保持要求を照合し、`updated_calls` と使用した `forwarding_requirements` を `refactorings` に返す。既存のネイティブ条件も確認する場合は `verify:true` または `deliver` を使う。 [保留した編集を修復する試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_call_scope.py)

## 保持した呼び出し条件をまとめて修復する

関連する構造編集の後に `{"op":"enforce_call_contracts"}` を置く。Kernel が違反している旧入口の利用制限を見つけ、該当する制限のすべてについて、確定版の同じ制限と実装済みの委譲を照合する。複数世代の委譲を経る場合は、制限に違反する呼び出しが解消するまで承認済みの移行をたどる。続いて、移行後の経路に対して確定版と同じ引数伝播条件を適用する。個々の要求 ID と実行順は Kernel が決める。

修正件数と適用した条件 ID は `refactorings` の `call_scope_replay` と `parameter_flow_replay` または `parameter_flow_replays` に入る。`updated_calls` は書き換えた呼び出しノードの数で、同じノードを複数世代にわたって移行しても一件と数える。委譲を照合できない場合、移行が同じ旧入口に戻る場合、従来値が一致しない場合は診断を返し、この操作による変更を作業版に残さない。`apply` の `verify:true` または `deliver` を組み合わせると、構造修正後の実行条件も照合できる。 [Git 統合での承認の参照先](BRANCH_MERGE.md#自動統合する条件)

## 後続リビジョンでの委譲契約

移行時に `introduce_variant` に `"retain_delegation":"旧料金 API は既定値 3 を使う"` を指定すると、Kernel が元の公開関数、新関数、型付き既定値を結び付け、同じトランザクションで保護付き要求を追加する。値には空白以外を含む要求文を渡す。検証応答 `verified_migration.retained_requirement` は追加した要求 ID。複合編集の `public_migration` にも同じ文を指定すると、確定時に本文・対象・委譲先・既定値・保護の有無を照合する。省略時はその移行リビジョンでの検証だけを行う。

既存の委譲にも構造操作で `requirement` を追加できる。たとえば `{"kind":"requirement","statement":"旧料金 API は既定値 3 を使う","targets":[17],"delegation":{"function":42,"default":3},"retained":true}` は、公開関数 17 がその仮引数を宣言順に転送し、最後に `i32` の 3 を付けて公開関数 42 を直接呼ぶことを要求する。複数の旧関数を同じ規則で検査できる。真偽値も指定できる。Kernel は関数と仮引数を ID で確認する。呼び出し前に値を `let` で名付ける場合、仮引数、先に定義した別名、定数の参照を追う。`i32` と `size` の定数の加減算を折り返しの規則で評価し、同じ型のゼロの加減算も調べる。ラッパーのこの部分で扱う文は、これらの規則で評価できる `let` に限る。

保存・再読み込み・作業版の検証時に照合する。結果が呼び出しになっている場合は、呼び出し先、引数の順番、リテラルの値・型、公開範囲を検査する。反例 `delegation_mismatch` は要求 ID と最初の対象関数、期待した委譲先と値を返す。委譲先の実装やほかの経路の意味、公開名や ABI の維持には、それぞれ該当の契約・テストが必要になる。

新 API が詳細なレコードを返し、旧 API がその一部を使う場合は `delegation:{"function":42,"project":46}` を使う。公開関数は元の引数を宣言順に 42 へ一度だけ転送し、その戻り値を関数 46 に渡して結果を返す。プロジェクトは変換関数 46 の意味を定め、Kernel は型・可視性と委譲の構造を検証する。変換関数は同じモジュールの非公開関数でもよい。 [詳細 API の事例](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SIMDUTF_OBSERVATIONS.md)

一つのフィールドを返す場合は `delegation:{"function":42,"field":51}` を使う。旧関数は 42 の戻りレコードからフィールド 51 を取り出す。型が同じ別のフィールドに切り替えた場合も委譲違反となる。

新しい契約の対象は、型がそろった公開関数の空の本体と戻り値の Hole でも保存できる。`check` は該当する `pending_delegations` に要求・公開関数・Hole の ID を返し、`verify` では保留中の契約を `structural` に含めない。Hole に到達するネイティブビルドは `unfilled_hole` を返す。両立しない契約は `conflicting_delegation_requirements`、満たした契約を同じ規則のまま Hole に戻す変更は `delegation_reopened` で拒否する。

[確定した委譲契約からラッパーを作る](COMPLETION.md#委譲契約から公開ラッパーを作る)。

`verify` の `structural` は確定版で成立する委譲要求の ID。実行ファイルと関数戻り値のネイティブ試験はそれぞれ `checks` と `function_checks` に現れる。委譲契約だけを持つライブラリにも使える。要件が変わったときは `set_requirement_retained` で保護を解除し、同じトランザクションで契約と実装を改訂して再度保護できる。

## 旧 API を保って詳細結果を公開する

既に計算している値を公開する場合は `expose_return_details` を使う。戻りレコードの型と、旧結果を保持するフィールドを指定する。残りの各フィールドには、旧関数の同じ型の仮引数か、最上位の本体ブロックで宣言したローカル変数を結び付ける。

```json
{"op":"expose_return_details","function":{"module":"decoder","name":"convert"},"variant":"convert_details","record":48,"legacy_field":49,"bindings":[{"field":50,"binding":21}],"retain_delegation":"旧 API は同じ変換結果の件数を返す"}
```

Kernel は元の本体を詳細関数へ移し、同じ順番で旧結果式を一度評価してから、追加の値を読む。旧関数は詳細関数を一度呼び、`legacy_field` を返す。旧関数とその仮引数の ID、呼び出し側、C 公開宣言を維持する。`retain_delegation` を指定するとフィールドを固定する保持要求も作る。`apply` の `refactorings` は `legacy`、`detailed`、`legacy_field` と、保持条件を作った場合は `requirement` を返す。`verify:true` を指定すると旧来の保存例も確定前に実行する。変換方式や新たに計算する値の判断は別途必要になる。 [ネイティブでの再現](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SIMDUTF_OBSERVATIONS.md#mizume-での再現と対照)

`observe_retained_examples:true` を加えると、確定版で旧関数を直接呼んだ保持例の入力を使い、指定したフィールドの各値を Kernel が観測する。旧関数と到達する依存は確定版と内容が一致している必要がある。ファイル操作、外部 C 呼び出し、Hole、依存の差し替えを含む例は利用できない。旧結果と既存の出力条件に合った例から詳細レコード全体と既存の出力条件を保持する。同じ入力と結果は一件にまとめ、`examples` に `source_revision`、`observed_examples`、`retained_examples` を返す。観測が旧例に合わないときは `observation_source_mismatch` になる。旧版が規定していなかった出力バイトや、どの束縛をどのフィールドに割り当てるべきかは、新 API の要求に基づいて別に検証する。
