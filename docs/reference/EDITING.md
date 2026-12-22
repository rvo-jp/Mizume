# モジュールの構築と互換変更
<!-- authority: agent -->

依存モジュールの取り込み、呼び出し関係の変更、保存済みの要求を使った補完を扱う。

## 別の SPG からモジュールを取り込む

`import_module` は同じプロジェクトディレクトリにある別の `.spg.json` から、一つのモジュールと、その関数・型が参照する依存モジュールを構造編集として取り込む。 `begin` と `commit` の間か、`apply` の `edits` に含める。`sha256` は小文字の16進数。既定の `scope:"snapshot"` はファイル全体を照合する。`scope:"module"` は、選択したモジュールを取り込む際に使うノードの内容と ID を照合する。ここには参照する型と依存モジュールも含まれる。別のモジュールの編集、スナップショットの整形やリビジョン番号はモジュールのハッシュに影響しない。

`mizume call text.spg.json overview '{"view":"module_pin","module":"delimited"}'` で保存版を照会できる。返る `scope` と `sha256` を依存先の指定に使う。指定した依存範囲が変わると `module_snapshot_changed` を返す。

別モジュールからは公開関数を参照できる。参照先のモジュールが同じスナップショットにあれば一緒に取り込む。すでに同名の依存があれば、固定した構造と一致する場合にその ID を使う。所属先のない関数、外部Cの境界、未完成の式を参照すると拒否する。取り込むノードには利用先の新しい ID を割り当て、参照も対応する ID に付け直す。応答の `imported_module.exports` に公開名と関数 ID を返す。既存の確定版と同名のモジュールがある場合は編集を拒否する。元の SPG に保存された実行入口や試験条件は元のプロジェクトで管理する。

取り込むコードが `policy_path` を使う場合、参照する共有定義とファイル効果方針も移す。方針は取り込む範囲の対象と引数に絞る。同じ要求に併記した CLI の読み取り予算や実行例は、元のプロジェクトに属する。既に取り込んだ共有依存の方針を、別の取り込みが改訂する場合は `module_dependency_conflict` を返す。 [方針でパスを定義する](FILE_IO.md#方針をパスの定義として使う)

仮引数の役割を取り込む場合、同じ修飾キーの役割が利用側にあれば型を照合し、利用側の ID と表示名を維持する。同じキーで型が異なるときは `module_dependency_conflict` で拒否する。

モジュールが `records` に公開したレコードは、それを参照する関数や型と一緒に所有元まで取り込む。共有依存と照合できれば、複数の独立した部品は同じ型とフィールドの ID を使う。応答の `imported_module.records` は、指定したモジュールが宣言する公開レコードの名前と型 ID の対応を含む。

### 公開関数の保証を利用側へ引き継ぐ

モジュールの `contracts` には、自分の公開関数かモジュール全体に対する保持要求の ID を記録する。取り込んだモジュールと推移的な依存の公開契約も固定版の照合範囲に入る。関数・仮引数・役割・フィールドの参照は利用側の ID に置き換わり、検証付き編集と発行で、その利用側が組み込む実装を検査する。同じ要求に実行例を併記した場合、例の管理は提供元に属する。 [一関数で結果を決める入力](VERIFICATION.md#指定した入力だけで結果が決まることを確かめる)・[一関数で変更できる項目](VERIFICATION.md#変更を指定したレコード項目に限る)・[関数またはモジュールの固定述語](VERIFICATION.md#述語を部品と一緒に配布する)

### 取り込んだモジュールを更新する

`update_module` は `module` に名前を指定し、`from` と `to` にそれぞれ `snapshot`、`sha256`、必要な場合は `scope` を渡す。ローカルのモジュールを旧版の構造と照合し、参照の対応をたどって利用先の ID を復元する。一致しない場合は `module_base_mismatch` で拒否する。Git で管理した過去の版から旧スナップショットを取り出せる。

コンポーネントを正本とする場合、`from` と `to` の両方に `component` と `sha256` を指定できる。両版に直接宣言されたモジュールが対象。コンポーネント内の宣言 ID を対応付け、各版を組み立てたときの依存の順や割当番号が変わっても利用先の参照を維持する。共有依存は旧版と同じ構造をたどって照合する。既存の公開仮引数はローカル ID の順も維持する。

同じ元 ID と役割を保つノードは利用先の ID を維持する。モジュールと既存の公開関数は元 ID・名前・署名を保つ。 公開引数を新しい仮引数ノードに置き換えた場合、既存の呼び出しの束縛は互換性を照合した公開位置に従って移す。実引数の評価順は維持する。公開仮引数に既存の役割がある場合は、対応する引数位置の役割の修飾キーを維持する。公開署名に現れるレコードは、両版で同じモジュールが表現を所有する場合に内部レイアウトを変更できる。従来の型を初めて非公開にする版では、レイアウトを維持したまま所有を指定し、現在の利用先がフィールドにアクセスしていないことを確定時の型検査で確認する。

表現を公開するレコードには、型名と既存フィールドの順序・定義を維持して、末尾に既定値付きのフィールドを追加できる。更新するモジュールの `records` と公開署名に現れる型、取り込み先で他のコードが参照する型にこの規則を適用する。`records` の既存型は同じ ID で公開を続ける。従来の構築式や保存入力は、新しいフィールドを既定値で補って利用する。`keeps_fields` を維持した更新では、追加されたフィールドも保持の検査に含まれる。C の戻り値と書き戻す長さにレコードの全フィールドを対応させる公開宣言では、型を拡張する際に対応も照合する。 [レコードの構築](DESIGN.md#レコード型とフィールドの同一性)・[C の戻り値とバイト長の対応](C_INTEROP.md#c-の利用側へバイト長を返す)

更新対象から参照が消えた依存モジュールも残す。他の利用側が共有できるため。取り込み先に登録された役割は、更新で最後の参照が外れても保持する。不要になった役割は通常の `remove` で削除できる。更新時に既存の依存を別の版へ置き換えることは拒否する。依存そのものを更新する場合は、それを `module` に指定する。

依存モジュールが更新対象の公開型や関数を参照する場合、その参照先の同一性を保ち、依存側の宣言を照合する。更新対象へ参照が戻る構成でも、変更範囲は指定したモジュールに留まる。

返り値の `updated_module` はモジュール ID、公開名と利用先 ID の対応、再利用・削除したノード数を含む。実行結果の保持は、保存条件を使う `deliver` または検証付きの `apply` で確認する。 [共有依存と利用側の検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/files/test_delimited_check.py)

旧版から取り込んだ保持方針が、新版でもそのモジュールや関数に適用される場合は、共有定義が参照しなくなっても利用側に保持する。後の版が同じ方針を再び参照した場合は、内容の一致を照合して利用側のIDを再利用する。

`contracts` の追加は互換更新で行える。既存の公開契約は宣言 ID、対象関数、参照する仮引数・フィールドを含む事後条件の定義を維持する。削除や定義の変更には `module_contract_changed` を返す。条件を維持した更新では、検証付き編集や発行の際に新しい実装を照合する。

### 依存モジュールからコンポーネントを組み立てる

`{"op":"assemble_component","component":"checker.component.json"}` を編集に指定する。コンポーネントのファイルを対象 SPG と同じディレクトリに置く。形式は `format:1`、依存を並べた任意の `dependencies`、ノード ID と構造化ノードの対応表 `nodes`、任意の `entry`。指定した入口を実行入口にする。入口を省略した場合は、組み立て前の入口を引き継ぐ。

各依存には `module`、`source`（`snapshot`、`sha256`、任意の `scope`）、外部参照の `bindings` を置く。同名のモジュールが組み立て先にある場合は、固定したスナップショットと構造が一致することを確認して再利用する。外部の公開関数、戻り値のレコード型、公開レコードのフィールドをそれぞれ `function`、`return_record`、`return_field` で指定する。公開関数の仮引数が参照する役割は、`parameter_role` に公開関数の `function` と役割の修飾 `key` を指定して束縛できる。フィールドはその宣言名を使う。関数が列挙型を返す場合は `return_choice` で型、`return_variant` で種類の名前を束縛できる。 公開レコードのフィールドが列挙型の場合は両方に `field` を指定して、フィールドの型から選ぶ。表現が非公開の型は型として束縛できる。内部フィールドを選ぶ束縛は拒否する。 直和型を返す関数には `return_sum` で型の ID、`return_variant` で種類の ID を結び付けられる。後者には公開された種類の `name` を指定する。

依存の `source` に `{"component":"library.component.json","sha256":"…"}` を指定すると、Kernel は正本のファイル全体を照合し、その依存も解決してから指定したモジュールを取り込む。必要なコンポーネントと SPG はすべて対象 SPG と同じディレクトリに置く。コンポーネントの参照鎖は先頭から最大32ファイル。照合に失敗した依存や、同名で構造の異なるモジュールがあれば組み立ては確定しない。

依存モジュールの `records` にある型には `{"kind":"record","name":"Profile"}`、そのフィールドには `{"kind":"record_field","record":"Profile","name":"days"}` を使う。名前は指定した依存モジュールの中で解決する。フィールドが別の名前付き型を指す場合は `record_field_type` に `record` と `field` を指定する。列挙型や直和型から種類を束縛する場合は `record_field_variant` にその `name` も指定する。型の提供元に公開関数を用意する必要はない。

コンポーネントの ID はファイル内で一意。ローカルのノードと宣言した外部参照だけを指す。取り込み先の割り当てと無関係なので、同じ公開名・型を持つ新版を使う場合は依存の指定を更新すればよい。未解決の参照や束縛があれば、編集途中の SPG も変更せずに診断を返す。通常の確定・発行時に全体の型と保持条件も検証する。 [配布済み実例の定義](https://github.com/rvo-jp/Mizume/blob/82bfa8f60fb7c03767a3d36a8f622ee25c230f87/apps/delimited-check/checker.component.json)

実行入口の仮引数など、組み立て後に一部の ID を使う場合は編集に `"symbols":[10,50]` を加える。`assembled_component.symbols` に指定したコンポーネント ID からその作業版のノード ID への対応を返す。宣言されていない ID は `unresolved_component_symbol`。同じコンポーネントを新しく組み立てるたびに、この対応で利用側の参照を解決できる。 [公開引数の照会と版の照合](AGENT_TOOLS.md#実行入口の公開引数と作用を取得する)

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

同じ入口と対象を後の変更にも適用するには、`retain_parameter_flow` に要求文を指定する。Kernel は対象と入口の仮引数、範囲外の従来値を保持条件にする。中継の仮引数、引数の順序、関数の内部構成は、各経路から同じ値が渡る限り変更できる。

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

CLI の入口、公開関数、C ABI、候補ファイルの発行検査や保存例の置換先として位置引数を受け取る関数には互換性の判断が要る。位置で保存されたファイル作用の条件を移動する場合も Kernel が編集を拒否する。構造トランザクションでは通常の型・参照・保存条件を検査し、`apply` の `verify:true` または `deliver` で既存の実行条件も照合できる。 [呼び出しの評価と束縛](NODES.md#式と局所状態)

## モジュールへ公開関数を加える

`{"op":"export_function","module":30,"function":124}` は、関数124をモジュール30の公開関数にする。関数が同じモジュールの非公開メンバーなら公開一覧へ加える。まだどのモジュールにも属さない関数は、所属と公開を同時に設定する。すでに同じモジュールで公開されていれば一覧を維持し、他のモジュールに属していれば診断を返す。JSON Lines の作業版と MCP・CLI の `apply` で利用できる。

新しい関数を挿入する操作の後、同じトランザクションにこの操作を含められる。Kernel は確定時に所属、公開範囲、モジュールの保持条件を検査する。`apply` の `refactorings[].exported_function` で公開した関数とモジュールの ID を確認できる。 [200関数での計測](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/API_PRESENTATION.md#公開関数の一覧を送り直さずに追加する)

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

作業版または MCP の `apply` の編集に `{"op":"implement_delegation","requirement":23}` を渡すと、Kernel がその要求にある保留中のラッパーを作る。公開関数・仮引数・戻り値ノードの ID を維持し、委譲先の呼び出しと転送引数、指定された既定値または結果変換を組み立てる。応答の `implemented_wrappers` は作った件数。MCP では `verify:true` を指定して保存済みの実行条件も確定前に検査できる。

フィールドを選ぶ委譲契約には `inherit_examples:true` を指定できる。Kernel は委譲先の保持例のうち、そのフィールドの期待値が保存され、依存の差し替えを使わない例を選ぶ。各公開入口へ、出力バッファの観測を含む入力と、そのフィールドの期待値を移す。同じ入口・入力・期待値の組は一件にまとめ、追加件数を `inherited_examples` に返す。すでに実装した入口にも、後から追加した条件を同じ操作で引き継げる。C 公開宣言を対象にした例は、`verify:true` または `deliver` でその C 入口から検証する。

`verify` の `structural` は確定版で成立する委譲要求の ID。実行ファイルと関数戻り値のネイティブ試験はそれぞれ `checks` と `function_checks` に現れる。委譲契約だけを持つライブラリにも使える。要件が変わったときは `set_requirement_retained` で保護を解除し、同じトランザクションで契約と実装を改訂して再度保護できる。

## 契約に従った実装の補完

### 固定した等式から戻り式を作る

`{"op":"complete_pinned_result","requirement":48}` は、固定済みの事後条件から公開関数の結果 Hole を埋める。条件は、観測する戻り値と、観測する入力だけを渡した純粋で停止する計算への呼び出しを比較する等式。要求に記録した束縛から、Kernel が元の引数やレコードの項目を読み、既存の計算を呼ぶ式を組み立てる。計算の本体はその関数で管理する。

等式の対象がモジュールの場合は、現在公開されている関数のうち結果が Hole のものを一度に補完する。役割で入力を選ぶと、各関数内の引数の並びに合わせて束縛できる。対象モジュールと補完件数は `completed_pinned_result.module` と `completed_functions` に返す。

戻り値の一項目を選んだ場合は、同じ型のどの入力を残りの項目の元にするかを、対象関数の `keeps_fields` に記録する。例外がその項目だけで、元の入力を一意に選べるときに、元の値を部分更新する式を作る。手書きの本体は維持する。入力だけでは値が決まらない条件や、残りの項目をどこから引き継ぐか決められない場合は診断を返す。

複数の項目を一度に構築するには、`requirement` に `keeps_fields` の条件 ID を渡す。Kernel は `except` の各項目について、対象関数とその公開モジュールに適用され、対象から計算を呼び出せる保持済みの等式を使う。等式が見つからない項目には `pinned_result_field_unresolved` を返す。関数固有の等式を先に候補とし、候補を選んだ後も、適用される全条件が同じ結果を許すことを確定前に照合する。更新対象が空なら入力レコードを返す。`completed_pinned_result.completed_fields` は補完した項目数。

対応する等式は `i32` の `equal`、`i64` の `i64_equal`、`size` の `size_equal`。補完を含むトランザクションは、`apply`、発行、JSON Lines の `commit` のいずれでも、確定前に全入力の保持条件と保存例を再検証する。違反や未確定の検査がある場合は保存版を変更しない。等式を指定した場合の `completed_pinned_result` は条件、補完した関数、参照した計算、部分更新の場合は項目の ID を返す。 [固定した述語と観測の指定](VERIFICATION.md#述語を部品と一緒に配布する)

### 旧 API を保って詳細結果を公開する

既に計算している値を公開する場合は `expose_return_details` を使う。戻りレコードの型と、旧結果を保持するフィールドを指定する。残りの各フィールドには、旧関数の同じ型の仮引数か、最上位の本体ブロックで宣言したローカル変数を結び付ける。

```json
{"op":"expose_return_details","function":{"module":"decoder","name":"convert"},"variant":"convert_details","record":48,"legacy_field":49,"bindings":[{"field":50,"binding":21}],"retain_delegation":"旧 API は同じ変換結果の件数を返す"}
```

Kernel は元の本体を詳細関数へ移し、同じ順番で旧結果式を一度評価してから、追加の値を読む。旧関数は詳細関数を一度呼び、`legacy_field` を返す。旧関数とその仮引数の ID、呼び出し側、C 公開宣言を維持する。`retain_delegation` を指定するとフィールドを固定する保持要求も作る。`apply` の `refactorings` は `legacy`、`detailed`、`legacy_field` と、保持条件を作った場合は `requirement` を返す。`verify:true` を指定すると旧来の保存例も確定前に実行する。変換方式や新たに計算する値の判断は別途必要になる。 [ネイティブでの再現](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SIMDUTF_OBSERVATIONS.md#mizume-での再現と対照)

`observe_retained_examples:true` を加えると、確定版で旧関数を直接呼んだ保持例の入力を使い、指定したフィールドの各値を Kernel が観測する。旧関数と到達する依存は確定版と内容が一致している必要がある。ファイル操作、外部 C 呼び出し、Hole、依存の差し替えを含む例は利用できない。旧結果と既存の出力条件に合った例から詳細レコード全体と既存の出力条件を保持する。同じ入力と結果は一件にまとめ、`examples` に `source_revision`、`observed_examples`、`retained_examples` を返す。観測が旧例に合わないときは `observation_source_mismatch` になる。旧版が規定していなかった出力バイトや、どの束縛をどのフィールドに割り当てるべきかは、新 API の要求に基づいて別に検証する。

### 保存した条件から呼び出し先を選ぶ

`{"op":"complete_call","function":52,"library":14}` は、関数 52 の戻り値の Hole を、モジュール 14 の公開関数への呼び出しで埋める。対象には空の本体と、直接呼び出した場合の保持済み戻り値例、承認した戻り値同値性、または承認した事後条件が必要。引数を宣言順で転送でき、同じスカラー型またはレコード型の結果を返す公開関数を最大8件まで検査する。通常の候補は純粋で、Hole がない。作業版、MCP とシェルの `apply`・`deliver` で使用し、合格した場合は `completed_call` と検証済み要求 ID を返す。

空の転送関数を実行入口自身に置くか、その入口から呼ぶ場合は、ファイル処理を行う候補も使える。入口に、パス引数ごとの読み書きだけを許す保持条件と、終了コード・ファイルを検査する保持例を用意する。Kernel は外部 C 呼び出し、出力引数への書き込み、Hole がある候補を除き、入口と影響先のファイル作用を検査してから、保存したネイティブ例を実行する。たとえば検査モードの読み書きを禁ずる条件を同じ入口に保存できる。確定した応答は `eliminated_by_file_effects` に作用違反で除いた件数を返す。候補が全滅した場合は、確認した作用違反があれば `file_effect` に対象・操作・パス引数を返す。静的条件は引数の役割を照合し、ファイル内容は保存例の範囲で検査する。

保存条件に合格した候補が一つあり、判定できなかった候補がなければ確定できる。複数が合格したときは `ambiguous_synthesis` と候補 ID を返す。候補の保存例に同じ入力で異なる観測があれば、`call_synthesis.separating_example` に入力元の要求 ID と各結果を付ける。承認した結果を `derive_example` で対象関数の新しい条件にして再試行できる。異常終了や時間切れは `synthesis_inconclusive` となる。判定の根拠は指定モジュールの候補と保存条件。 [XXH32 での検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/API_MIGRATION.md#保存例から既存の実装を選ぶ)

ネイティブ実行で未判定になった場合、`call_synthesis.native_failure` に最初の該当候補のID、候補照合または承認済み観測の再生、実行段階と状態を返す。直接呼び出しとC公開入口を区別し、両方を含む一括実行には `mixed` を返す。個別に実行した入力には対応する要求IDを一つ付ける。外部作用のため評価を開始できなかった場合は、その段階だけを示す。未判定の候補全体は `inconclusive` で確認できる。

保存例で区別できない純粋な関数候補が2～8件ある場合は、必要に応じて一つの入力で異なる戻り値を得られるかを Z3 で調べる。3件以上では、同じ戻り値になる候補の最大数が小さい入力を優先する。見つけた入力は各候補のネイティブ実行で照合し、`call_synthesis.computed_example` に `inputs` と `returns` を返す。各戻り値には候補の `function` と `actual` が付き、3件以上では一つの回答の後に残りうる最大数 `max_remaining` も返す。全候補の戻り値が全入力で同じと証明したときは `equivalent_results:true` を返し、実装の選択を保留する。ソルバーなし、未対応の式、期限切れでは証明済みと扱わない。 [4候補の PNG 比較](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/RESULT_POSTCONDITIONS.md#四候補を二つの質問で選ぶ)

`apply`・`deliver` では、`complete_call`、`complete_affine`、`complete_integer_holes` のいずれか一つを、対象関数の保持例に続けて編集配列の最後に置ける。先行する編集には、対象関数を直接指す、実装差し替えを指定しない保持結果例の `insert` または `derive_example` を使う。`complete_call` では、対象関数の結果証明や事後条件の `insert` も使える。順番や対象が違うと `invalid_edit` に該当する編集の位置と補完対象の関数 ID を返す。条件の保存と補完は一度に確定する。 [PNG の同点判断](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/RESULT_POSTCONDITIONS.md#候補を区別する入力を求める)

`preserve_result_from` の保持要求を影響先から選び、各候補の転送先について承認した結果と照合する。判定不能の候補が残った場合は `synthesis_inconclusive` に候補 ID と理由を返す。合格時の `equivalence_trials` は同値性を個別に照合した候補数、`eliminated_by_equivalence` はそこで相違を確認した候補数。空のスカラー転送関数では、最初に確認した反例を残りの転送先にも一括で試せる。確認した不一致だけを除き、件数を `eliminated_by_shared_counterexample` に返す。ほかの保存例があるプロジェクトでは、それにも合格した候補が一つに決まれば確定する。 [QOI での実装選択](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SCALAR_COMPATIBILITY.md#承認した振る舞いから実装を選ぶ)

`complete_call` は、引数と結果をそのまま渡す既存の純粋な転送関数も更新できる。既存の呼び出しと引数の ID を維持し、対象や影響先の結果条件または事後条件で、転送先を一つに決める。対象のフィールドや受理範囲を指定した結果条件も使える。呼び出し元で得た反例は、そのまま候補関数の入力には使わない。新しい対象関数の保持条件を追加する場合は、同じ `apply` または `deliver` の `edits` で `complete_call` の前に置く。確定時は保存した結果条件と事後条件も検査する。

`postcondition` を保持した場合は、各候補の結果を承認した条件関数と組み合わせ、反例を確認できた候補を除く。候補ごとの判定数は `postcondition_trials`、除いた件数は `eliminated_by_postcondition` に入る。保存例、同値性、事後条件が併存する場合はすべて成立する候補に限って確定する。事後条件だけで選択できる場合もあり、合格が複数または判断不能が残る場合は選択を保留する。 [PNG の同点規則での検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/RESULT_POSTCONDITIONS.md#png-の同点規則から実装を選ぶ)

#### 承認した旧バイナリで候補を絞り込む

対象の空関数を指す C 公開宣言があり、そのシンボルが旧ライブラリで動く場合、`complete_call` に `native_oracle:{file,header,sha256,export}` を渡せる。プロジェクトディレクトリから旧ライブラリと対応するヘッダーを指定し、承認したライブラリの SHA-256 と C 公開宣言の ID を渡す。対応する引数と戻り値は `i32` と `size`。要求者が承認した信頼できるライブラリを使う。

初めの保持例や証明で候補が複数残ると、Kernel は出力が分かれる入力を求め、ネイティブで確認した各候補の値を旧ライブラリの観測と照合する。旧ライブラリの SHA-256 を読み込み前に確認し、観測ごとに別プロセスで同じ結果を得ることを確かめる。一意になれば、新しい結果を C 公開宣言の保持例として保存し、選んだ実装で再実行してから確定する。`completed_call.native_oracle` に旧ライブラリの SHA-256、各保持例 ID と残候補数を返す。

実測値を返す候補がなければ `native_oracle_disagreement` に入力、候補の値、`oracle_result` を返す。区別する入力を確認できない場合も確定を保留する。この観測は選んだ入力についての根拠であり、旧実装との全入力の同値性を要求する場合は、対応する証明が必要になる。 [観測と確定の統合試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/compatibility/lz4/test_lz4_ring_selection.py)

### 保存例からアフィン式を構築する

`complete_affine {function}` は、引数が0～16個の `i32` で、戻り値が `i32` の空の公開関数を対象にする。式の範囲は定数と各引数の定数倍の和。32ビットでラップする演算を使う。対象関数に直接付いた保持例を最大128件使い、この範囲で係数が一意なら型付き Hole を埋める。保存済みの条件をネイティブ実行で照合し、`completed_affine` に定数と引数順の係数を返す。

矛盾があれば `inconsistent_affine_examples` で拒否する。係数を一意に決められない場合は `underdetermined_affine_expression` と、`affine_synthesis.independent_inputs_needed`、`witness.inputs`、まだ両立する二つの式の出力例を返す。出力例のほかにも条件を満たす値がありうる。`witness.inputs` で承認された値を得て、保持例の追加を先に、`complete_affine` を最後に送ると、条件と構築を一つのトランザクションで確定できる。 [SQLite の実測](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/AFFINE_SYNTHESIS.md)

`complete_affine` に完全な Git ID の `reference_commit` を指定すると、承認済みの同じ公開関数を原点と各単位ベクトルで実行し、必要な保持例を Kernel が取得する。候補の関数は既に純粋な実装を持つ場合にも置換できる。関数・引数・C 宣言の ID を維持し、生成した式が承認版と全入力で同じ結果を返すことを検証する。結果が違う場合や証明できない場合は `affine_reference_unproved` で拒否する。合格時は同値性の要求を保存し、`completed_affine.reference` に参照コミット・要求 ID・追加した例数を返す。

### 承認版の結果を保ちながら整数の Hole を埋める

`complete_integer_holes` は `apply` の単独編集、または対象関数の直接の保持例に続く最後の編集に置く。`function` は承認版と現行版の同じ公開関数を指す。引数は0〜4個の `i32`、戻り値は `i32`。同じ関数の中にある `i32` の Hole を1〜6個 `holes` に列挙し、各値の許容範囲を包含端の `min` と `max`、承認版を完全な Git ID の `reference_commit` で指定する。

Kernel は候補の演算と分岐を保ちながら、承認版と結果が異なる入力を求め、候補の値を絞る。全入力で同じ結果を返すと確認できた候補を、保存例と残りの証明を検査して確定する。`completed_integer_holes` に `assignments`、比較に使った `counterexamples` の件数、引き継いだ要求 ID と参照コミットを返す。同じ振る舞いを持つ複数の割当は、許容範囲と既存の要求の下で候補になりうる。

`predicate` に承認版の公開関数 ID を指定すると、出力条件を使って値を決める。条件関数は対象の各引数と最後に `i32` の結果を受け取り、`bool` を返す。この経路は、条件を承認した時点に存在しない新規関数にも使える。条件を満たさない入力を求め、すべての入力で条件が成立する割当を選ぶ。

対象関数と、そこへ到達する純粋なスカラー関数の保存例も探索に使う。呼び出し元で行う引数・結果の計算を含め、観測した入口から評価する。`i32` と `u32` が直接対応する C 公開例も扱う。対象に近い入口から最大32件を集め、同じ関数・入力・戻り値の組はまとめる。依存の置換や、記号的に扱えないループを含む例は通常のネイティブ検証で評価する。選んだ割当は全保存例と残りの証明でも検査する。合格時は条件関数とコミットを保持した `postcondition` を保存する。`completed_integer_holes.predicate` はその条件関数の ID。 [Paeth 予測関数での実証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/INTEGER_HOLE_SYNTHESIS.md#出力条件から新規関数の同点規則を決める)

戻り値が許容範囲内で一意に定まることを要求する場合は `require_unique_result:true` を指定する。別の割当で結果が変わる入力が存在しないと全域で証明できれば、`completed_integer_holes.unique_result:true` を返す。一意性の判定は、その作業版の実装の骨格と許容範囲に対して行う。後続の確定で検査する条件は、保存した `postcondition` と既存の保持要求。異なる結果の二候補が承認した条件、既存の保存例と証明に通った場合は、確定せず `integer_holes_ambiguous` を返す。`result_equivalence.inputs` は二候補を区別する入力で、`baseline_result` と `candidate_result` はネイティブで確認した両候補の値。必要な値を選び、その入力の直接の保持例を同じ `apply` の先頭に置くと、例の追加と補完を一括で確定できる。保存例に失敗した候補はその診断を返し、曖昧と判定しない。 [不完全な仕様から判断に必要な一件を取り出す試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/INTEGER_HOLE_SYNTHESIS.md#未決定の戻り値だけを質問する)

複数の `i32` 入力を使う一部の式では、実装と承認済み述語で同じ結果になる入力をまとめて探索する。Kernel が上位ビットを観測できないことを証明した場合だけ入力を絞る。入力が絞れない場合や、その探索では判定できない場合は全幅の入力で検査を続ける。 [証明と測定](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/INTEGER_HOLE_SYNTHESIS.md#証明で探索する入力を絞る)

指定の構造で扱えない場合は `integer_holes_unsupported`、許容値のどの組み合わせも反例を満たせない場合は `integer_holes_incompatible`、探索や全域検証を完了できなければ `integer_holes_unresolved` で確定を拒否する。探索回数とソルバーの実行時間には上限がある。 [試作と対照](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/INTEGER_HOLE_SYNTHESIS.md)

### 互換性を保つバイト更新を選ぶ

既に実装済みのバイト走査に直接の `preserve_result_from` がある場合は、`complete_call {function,library}` で1バイト更新だけを置き換えられる。 `function` は走査全体の公開関数。 `library` は同じ更新署名の純粋な候補を公開するモジュールで、最大8関数が対象になる。Kernel が現在の走査から呼び出し位置と引数を取得する。全入力に対する承認済みの結果と、そのほかの検証を満たす候補が一つの場合に確定する。結果の `completed_call.call` は同じ ID で更新したノード。複数候補や確認できない候補があると確定を保留する。 [CRC32C の候補選択](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SCALAR_COMPATIBILITY.md#複数の更新候補から互換なものだけを選ぶ)

確定済みの保持要求を通じて同じ走査の更新を使うファイル入口も、今回の編集で委譲契約・対象や入口関数の宣言・引数・本体を変更していなければ、同じ候補に切り替える。ファイル側では対応する呼び出しの ID、実引数、評価順を保つ。入口とその利用側に付いた検証条件も候補の判定に含める。応答の `completed_call.refreshed_file_reports` は切り替えた入口数。別の走査が同じ更新関数を使っていても、その走査はそのまま使える。 [ファイル投影の契約](FILE_IO.md#バイト列とファイルで同じ計算を使う)

新規構築で1バイト更新をすでに選んだ場合は、`implement_byte_fold {function,update}` を使う。対象は `(State, byte_view) -> State` の空の本体と戻り値の Hole。更新は `(State, i32) -> State` の完成済みで作用を持たない関数を指定する。Kernel がバイト順の走査を作り、`implemented_byte_fold.call` に更新の呼び出し ID を返す。既存の版がなくても使え、保存済みの結果例は `verify:true` または発行時に照合する。

同じ署名と直接の保持条件を持つ空関数では、戻り値を Hole にして `complete_call {function,library,byte_fold:true}` を送る。Kernel が初期状態、添字、ループ、バイトの読み取り、選択した更新への呼び出しを組み立てる。呼び出し ID に加え、埋めた戻り値の ID を `completed_call.hole` に返す。候補が一意に決まらない場合は空関数を維持する。 [CRC32C の生成](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SCALAR_COMPATIBILITY.md#空の関数に走査を組み立てる)

### 保存例から条件分岐を組み立てる

`{"op":"complete_dispatch","function":52,"library":14,"flag":51}` は、空の公開関数 52 の `bool` 仮引数 51 の値に応じて、ライブラリの純粋な公開関数へ委譲する。残りの仮引数を同じ順で受け取り、同じスカラー型を返す関数が最大 8 件まで候補になる。両方の `bool` 値について、対象関数を直接呼ぶ保持例を合計 2〜64 件指定する。

Kernel は保持例の入力からフラグを除いて候補をネイティブ実行し、真と偽でそれぞれ一つに絞る。候補の組み合わせを一つずつ実行せず、同じ候補関数の同じ引数は結果を共有する。採用した呼び出しと分岐を構造として生成し、たどり着く場合にだけその呼び出しを実行する。元の関数、仮引数、Hole の ID を維持し、全保存例に合格したとき `completed_dispatch` と検証した件数または ID を返す。MCP では単独の編集として使う。

`retain_delegation` に要求文を指定すると、フラグと両方の委譲先を保持契約として保存し、`completed_dispatch.delegation_requirement` に ID を返す。後の変更では、指定したフラグで分岐し、残りの引数を順に渡して、その枝の指定先を一度呼んだ結果を返すことを静的に検査する。委譲先を事前に指定する場合は、対象の Hole と `delegation:{"flag":51,"when_false":40,"when_true":41}` を保存し、`implement_delegation` を使う。

候補が複数残った値について、反対のフラグ値の保存入力で候補が異なる場合は、`ambiguous_dispatch` に `from_requirement`、`flag_position`、設定する `flag_value`、候補の戻り値を提示する。その入力に望む結果は要求者が決め、`derive_example` で保存できる。候補の中に検査し切れないものがある場合は `dispatch_inconclusive` を返して確定を見送る。 [XXH32 の再現](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/API_MIGRATION.md#保存例から二つの分岐を完成させる)
