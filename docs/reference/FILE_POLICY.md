# ファイルの許可と読み取り予算
<!-- authority: agent -->

モジュールや実行入口が使える入力・出力の役割を指定し、読取り量を制限する。 [ファイル処理](FILE_IO.md)・[出力の発行](FILE_PUBLICATION.md)

## ファイル効果を照会して保存条件にする

公開関数の呼び出し先を探すときは、MCP または `mizume call` の `overview` で、`view:"public_api"` と `for_call` を使う。確定版で宣言と作用を照合し、保存上の変更は行わない。後続リビジョンへ同じ制約を引き継ぐには、保持要求の `allowed_file_effects` を使う。 [照会の入力・応答](AGENT_TOOLS.md#型とファイル作用で呼び出し先を探す)

MCP またはシェルの `overview {"names":["facade"],"include_file_effects":true}` は、関数ごとに `file_effects` を返す。`read` と `write` は、それぞれ到達し得る読み取りと書き込みを示す。`pending` は到達する Hole の情報。どの項目も、操作のある `function`、`operation`、間接呼び出しの場合は最初の `first_call` を持つ。`file_effect:"write"` または `"read"` で該当する関数を絞り込める。名前・モジュール・`after` で範囲を絞る方法も使える。

```json
{"kind":"requirement","statement":"入力を読むが書き換えない","targets":[52],"retained":true,"allowed_file_effects":["read"],"exit_code":null}
```

`targets` に関数 ID を指定すると、その関数を検査する。空の許可リスト `[]` は読み書きの両方を禁止する。保持した条件は呼び出し先の編集にも適用される。逸脱を含む変更は `file_effect_not_allowed` で拒否する。診断の `node` は要求 ID。`file_effect` は対象関数と逸脱の種類を含む。`file_effect.witness` の `operation` は実際の操作を、間接呼び出しの `first_call` は最初の呼び出しを指す。許可リストの項目を `{"effect":"write","parameter":6}` と書くと、対象関数の仮引数 6 を由来とする書き込みに限定する。仮引数 ID が同じなら、名前や引数の順を改訂しても同じ宣言を指定する。複数の項目を並べると許可の和集合になる。文字列の `"write"` は引数の由来を問わず書き込みを許可する。許可外の引数を使い得る変更は `file_path_not_allowed` で拒否し、診断にその仮引数 ID を返す。`check` と `verify` は、まだ Hole を含む条件を `pending_file_effects` に含める。他の保存条件を満たせばこの状態でも SPG を保存できる。Hole を解消した編集の確定時に同じ条件を再検査する。`verify` の `structural` に入るのは確認できた条件。ネイティブ検証付き編集の `verified_requirements` は従来どおり実行条件を示し、未確定のファイル効果条件があれば別のフィールドに返す。

独立した `command_line.output` への書込みは、実行ファイルが候補の発行時に行う。生成関数の書込みとして `allowed_file_effects` を検査する範囲は、その関数の処理から到達する書込み。発行を含む実行入口全体の作用は `overview` の `entry_contract` で確認できる。実行入口で明示した `protect_inputs` のメタデータ照合は、保存する許可条件でも入力への読取りとして扱う。

真偽値の特定の入力にだけ条件を課すには、`allowed_file_effects` に次のオブジェクトを指定する。関数一つを対象にする場合は、`when.parameter` にその関数の `bool` 仮引数 ID を指定できる。`when.argument` は0始まりの位置を指定し、対象の各関数でその位置に `bool` が必要。モジュールや複数の関数には、位置か次節の役割 ID を使う。`allow` では無条件の配列と同様に、作用の種類、パス仮引数 ID、0 始まりの引数位置で許可を指定する。条件付きの要求でパス仮引数 ID を指定した許可は、その仮引数を宣言した関数に適用する。空ならファイル効果を禁止する。

```json
{"kind":"requirement","statement":"保留時はファイルを開かない","targets":[52],"retained":true,"allowed_file_effects":{"when":{"parameter":6,"equals":true},"allow":[]}}
```

`allow:[{"effect":"read","parameter":7}]` は、その条件の下で仮引数 7 に由来する読み取りだけを許可する。

Kernel はその値を前提に分岐と呼び出しをたどり、条件式自身が行う操作も検査する。呼び出す際は真偽値と実引数のパスの由来を対応付ける。確定できない分岐は両側を調べる。実行入口では、別の分岐だけが呼ぶ外部コードでも、リンク時に初期化処理が組み込まれる可能性があるため未確認とする。保持契約として未確認の間は発行できない。`for_call` では、宣言した真偽値を指定して条件付きの保証も照合できる。 [保留経路の実測](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/DEFERRED_RELEASE.md#条件を作用の契約として表す)

モジュール ID を `targets` に指定すると、Kernel が各リビジョンの公開関数を選ぶ。将来公開した関数も同じ要求で検査される。複数の関数でパスの役割を共有する場合は、次のように0始まりの位置を使う。指定した位置はすべての対象関数で `path` 型を要する。モジュールを含む要求では、個別の仮引数 ID に代えて、位置、役割 ID、または作用の種類を使う。

```json
{"kind":"requirement","statement":"入力は第1引数から読み、出力は第2引数に書く","targets":[52],"retained":true,"allowed_file_effects":[{"effect":"read","argument":0},{"effect":"write","argument":1}]}
```

公開が追加された結果、許可外の作用やパス引数の不一致が生じる変更は確定前に拒否する。未完成や外部呼び出しのため確認できない条件は `pending_file_effects` に入る。厳密な `verify` は未確認の条件を拒否する。`deliver` は、保持したファイル効果や委譲条件が未確認なら、要求 ID と `pending_condition` を返し、発行前に止める。モジュールの公開関数が0件の間も要求を保持できる。 [200関数と後続の公開追加](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/API_PRESENTATION.md#新しい公開関数にも同じ作用の制約を適用する)

条件付きの方針でも、`when.argument` と `allow` の位置は新しい公開関数に適用される。`{"when":{"argument":2,"equals":true},"allow":[{"effect":"read","argument":1}]}` は、第3引数の真偽値が真のときに、第2引数からの読み取りだけを許可する。

`overview` の `include_file_paths:true` は、`file_paths.read` と `file_paths.write` に仮引数ごとの証拠を追加する。各効果の `count` は全由来数、`origins` は最大 8 件。`parameter:null` は由来が未確定。実行時のファイルの同一性はこの照会の対象外。

### 引数の並びが違う関数に方針を適用する

ファイル効果の方針では、渡すパスに `path` の役割、作用の可否を分ける条件に `bool` の役割を使える。 [役割の宣言と仮引数への割当て](DESIGN.md#仮引数の役割)

```json
{"kind":"parameter_role","key":"example.reports/source","name":"source","ty":"path"}
{"kind":"parameter","name":"input_file","ty":"path","role":60}
{"kind":"requirement","statement":"1次入力だけを読む","targets":[52],"retained":true,
 "allowed_file_effects":[{"effect":"read","role":60}]}
```

この例では役割の ID は60。条件付きの方針では `when:{"role":61,"equals":true}` により、`bool` の役割61を使える。要求が適用されるすべての関数は指定された役割を宣言する。モジュールに後から公開する関数も検査する。呼び出しの実引数は引き続き署名の順に指定する。

### ファイル効果の方針を適用する

`{"op":"enforce_file_policy","requirement":80}` は、現在の作業版の要求 80 の許可条件を使う。許可外と判明した直接のファイル操作では、実行する関数自身の許可引数が一つなら、パスの `read` をその引数に付け替える。呼び出し先の仮引数が一種類のファイル効果だけに流れる場合は、条件の対象となる呼び出し元で、その実引数の `read` を付け替えられる。`path` 型のHoleは、仮引数を指定した許可を根拠に補完する。直接の操作と呼び出しのどちらでも、一つのパスが担うすべてのファイル効果について、共通の許可引数が一つ必要。候補は、同じ関数に適用される他の無条件の許可と、実行入口で定めた書き込み先にも従う。明示した `read` の付け替えは、選んだ方針によって必要になる場合に限る。JSON Lines のトランザクションや `apply` で、条件を追加する編集の直後に使える。発行先などを別の要求に保存した場合も、補完後にその要求を含むすべての構造条件を検査する。`apply` に `verify:true` を指定すると、変更後の既存の実行条件も確定前に検証する。

操作で指定する ID は無条件の方針を指す。条件に使う真偽値仮引数のすべての組み合わせで、全作用に許可されるパス引数が一つなら、Kernel がパスを選ぶ式を作る。使用した条件は確定前に再検査する。生成する式は分岐一つにつき三つの新しい ID を使う。同じバッチでは、その後の `insert` が次の ID を使う。補完操作全体で生成できるノード数を超える場合は `file_policy_work_limit` を返す。

`routed_file_operations` は変更した直接操作のパス式数。同じパス式に複数の効果があっても一件として数える。`routed_call_arguments` は付け替えた呼び出し引数数で、0 件なら省略する。共通の許可先が複数なら `ambiguous_file_destination`、個々の効果と適用条件に候補があっても共通の引数がなければ `conflicting_file_destination` を返す。計算式の評価を消す場合や、対象関数に適用した方針に未確定の経路やHoleが残る場合も、確定せずに診断を返す。引数を付け替える条件と保証の範囲は設計文書に記載する。 [呼び出し先を共有する場合](DESIGN.md#ファイル効果を保存する契約)

`ambiguous_file_destination` の `file_routing` には、対象の `function`、編集するパス式の `path`、関係する `effects` が入る。`candidate_count` は候補の総数。`candidates` は許可を満たす仮引数の ID と名前を、関数の仮引数順で最大8件返す。入力の役割を決めたら、その引数を読む `read` を指定して再試行できる。失敗したバッチで追加する予定だった式は、元の `insert` を直して同じリビジョンに再送する。既存の式は `path` の ID を指定する `replace` で編集する。

### 方針をパスの定義として使う

`{"kind":"policy_path","requirements":[80,81]}` をファイル操作のパス式として使う。指定する ID は、操作を含む関数に適用される `allowed_file_effects` の要求。Kernel はその操作のすべてのファイル効果を調べ、指定した方針の共通許可が真偽値の各組み合わせで一つのパス引数を選ぶことを確認する。候補がない場合や、候補を一つに絞れない場合は `policy_path_not_unique` を返す。短い反例を得られた場合、`file_selection` に `function`（対象関数の ID）、`effects`（対象の作用）、`when`（真偽値仮引数の `parameter` ID と `equals` の組）を返す。その入力条件の下で候補が0件なら `paths:null`、複数ならどちらも許可される二つのパス仮引数 ID を示す。解析や展開が処理の上限に達した場合は `file_policy_work_limit` を返す。

作業版のファイル操作に `path` 型のHoleが複数ある場合、`{"op":"bind_file_paths","requirements":[80,81]}` で一括して定義できる。異なる `allowed_file_effects` の要求 ID を一つ以上指定する。Kernel はすべてが適用される関数を選び、ファイル操作の直接のパスを補完する。`bound_file_paths` は変更した式の数で、対象のHoleがなければ0を返す。方針が効果自体を禁止している場合は、通常の検査が `file_effect_not_allowed` を返す。選択式が一意に決まるかは、作業版全体の検査で確認する。

複数の箇所で同じ方針の組を使う場合は、定義を共有できる。パス式と一括操作では `requirements` または `definition` の一方を指定する。

```json
{"kind":"policy_path_definition","requirements":[80,81]}
{"kind":"policy_path","definition":90}
{"op":"bind_file_paths","definition":90}
```

ここでは共有定義の ID が90。定義の `requirements` は、ファイル効果を宣言した異なる要求を一つ以上指定する。要求の追加や入れ替えは定義を `replace` して行う。各パス式の適用先と一意性を改めて検査する。定義から外した要求も、適用範囲内では引き続き効果の制約になる。

方針を同じ ID で改訂すると、この式を使う箇所の選択を再計算する。各パスのノードは同じ ID を使い続ける。明示した `read` と `if_value` は記述した式の意味を持ち、改訂後の方針への適合を通常どおり検査する。保持した方針の改訂には既存の保持解除と改訂の操作を使い、保存済みの実行例を `verify:true` で照合できる。 [保持した要求の改訂](DESIGN.md#編集と永続化)・[方針の意味論](DESIGN.md#ファイル効果を保存する契約)

## 読み取り上限を実行入口で指定する

要求の `file_read_limits` に最大バイト数を指定する。実行入口の `path` 仮引数に絞る場合は、仮引数 ID を `parameter`、役割 ID を `role` のいずれか一方で指定する。次の例では実行入口 52 の仮引数 6 に 1 MiB の上限を付ける。

```json
{"kind":"requirement","statement":"入力を 1 MiB まで読み込む","targets":[52],"retained":true,"file_read_limits":[{"parameter":6,"max_bytes":1048576}],"exit_code":null}
```

`targets` には現在の実行入口のみを指定する。既定の `scope:"per_read"` は読み込み一回ごとの上限。`scope:"per_invocation"` は一回の実行中の累計上限。どちらの値も 0 以上 4,294,967,295 以下。両方の指定を省くと、一回の上限はすべてのパスにかかり、累計の残量は異なる引数由来の読み取りにも共通になる。たとえば `{"max_bytes":1048576,"scope":"per_invocation"}` は、すべての読み取りを合わせて 1 MiB まで受け入れる。

同じ引数・同じ範囲に複数の要求がある場合は最も小さい上限を使う。共通の条件と引数別の条件がある場合は両方を適用する。コンパイラが引数と読み取り予算を一緒に渡すため、後で追加した呼び出し先でも実際に読み込む段階で同じ条件を使う。上限超過の既定の終了コードは65。操作に上限超過を扱う分岐や状態変数を指定した場合は、その指定に従う。一回の上限の指定がなければ 8 MiB を適用する。`byte_buffer` の確保上限は8 MiBで、指定した読み取り上限が大きくてもこの型の上限を適用する。 [実装と保証範囲](DESIGN.md#バイトバッファとファイル)

保持した読み取り上限を承認版から引き継ぐ発行では、パス引数の元のコマンドライン上の位置を使う。仮引数を並べ替えた場合も、同じ位置を以前より緩い上限で読む候補は拒否する。
