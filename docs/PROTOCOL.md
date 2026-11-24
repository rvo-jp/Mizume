# 構造操作プロトコル

`coctra session <project.spg.json>` を起動し、標準入力から 1 行につき 1 個の JSON 要求を送る。標準出力に 1 行の JSON 応答を返し、セッションが続く間は次の要求を受け付ける。入出力は UTF-8。パスはプロセスの作業ディレクトリから解決する。ローカルで信頼できるクライアント向けのインターフェースである。

新しいプロジェクトのリビジョンは 0。最初の `commit` でファイルを保存する。状態を調べる最初の要求は `{"op":"inspect"}` とする。起動に失敗すると診断を 1 行返して終了する。EOF でセッションを閉じると作業版が破棄される。確定の応答を受け取れなかった場合は、開き直してリビジョンとノードを確認する。

成功応答は `{"ok":true,"result":...}`。失敗応答は `{"ok":false,"diagnostics":[...]}`。診断は `code`、`message`、該当すれば `node` を持つ。型不一致では `mismatch.expected` と `mismatch.actual` も返る。メッセージの文面は表示用で、クライアントの判定にはコードを使う。

`invalid_fixture_name` は要求のノード ID と `fixture` を返す。`fixture.field` は `inputs`、`files.setup`、`files.expect` のいずれかで、`inputs` では 0 始まりの `index` も返る。`name_prefix` は問題の名前の先頭 32 Unicode スカラー値まで、`byte_length` は名前全体の UTF-8 バイト数。各フィールドで最初の不正名を報告する。同じ診断が MCP の一括編集でも返る。

| `op` | フィールド | 成功結果・動作 |
| --- | --- | --- |
| `inspect` | 任意の `view`、任意の `node` | スナップショット全体、または指定 ID の `revision`、`id`、`node`。 |
| `check` | 任意の `view` | `diagnostics` と `holes`。Hole は `node`、`ty`、参照候補の ID 配列 `bindings`、呼び出し候補の ID 配列 `functions` を持つ。 |
| `begin` | `revision` | 肯定応答の時点で、指定した確定リビジョンの作業版を作成。 |
| `insert` | `node` | 新しい `id` を割り当てる。 |
| `replace` | `id`、`node` | ID を保持して置換する。同じ役割のノードを指定する。 |
| `remove` | `id` | 指定したノードを削除する。 |
| `set_requirement_retained` | `id`, `retained` | 要求の保持を設定・解除する。 |
| `set_entry` | `entry` | 関数 ID を指定する。解除は `null`。 |
| `diff` | 任意の `base` | ID を昇順の `added`、`removed`、`updated` で返す。入口が変われば `entry.before` と `entry.after` を返す。 |
| `commit` | 任意の `call_policy` | 作業版を検証して保存し、新しい `revision` を返す。 |
| `rollback` | なし | 作業版を破棄する。 |
| `compile` | `output` | 確定版の `revision` と生成先 `output` を返す。出力先ディレクトリは事前に用意し、ファイル名は空いているものを指定する。 |
| `verify` | なし | 確定版の `revision`、`execution`、`checks`、手動確認の要求 ID 配列 `manual` を返す。入力またはファイル条件がある実行では `runs` を含む。 |

`inspect` と `check` の `view` は `committed`（既定）または `draft`。`check` は対象を解析できた場合、検証上の問題があっても応答の `ok` は `true` とし、`result.diagnostics` に問題を返す。包含関係をたどれない場合は壊れた辺の診断を返し、到達不能なノードの診断は包含関係が整った時点で行う。

編集には作業版が必要。挿入や置換を組み合わせて親子関係と参照を接続する。`remove` と `replace` は単一ノードを操作し、不要になる子や参照も編集側で更新する。`diff` は既定で確定版から作業版への差分を返す。`base` に同じプロジェクトの過去のスナップショットのパスを指定すると、その版から現在の確定版への差分を返す。

`verify` は終了コードの条件があれば確定版を一度生成し、`inputs` と `files.setup` の組ごとに独立した一時ディレクトリで実行する。実行時間の上限はケースごとに 2 秒。要求ごとに `requirement`、`expected`、`passed` を返す。入力またはファイル条件があれば、`runs` に `inputs` と `execution` が並び、各チェックの `run` は対応する 0 始まりの位置を示す。引数とファイル条件が空の場合はトップレベルの `execution` に結果が入る。`execution.status` は `exited`、`terminated`、`timed_out` のいずれか。`checks` が空なら実行した自動検証は 0 件。

要求の `inputs` は終了コード条件と一緒に指定する。入口が選択済みなら、確定時に入力の個数と型が入口に一致するか検証する。引数を取る入口で個数違いによる終了コード `64` を期待する場合は、個数の異なる `inputs` を保存できる。その実行は `runs` に記録される。コマンドライン表現は [具体設計](DESIGN.md#ネイティブ入口) を参照。

ファイルを検証する要求は `files.setup` で実行前のファイルを、`files.expect` で実行後の期待値を指定できる。ファイル内容は UTF-8 文字列、0～255 の整数配列、または同じ 1 バイトを繰り返す `{"byte":128,"count":1048576}` の形で指定する。反復の `byte` は 0～255 の整数、`count` は 0 以上の整数で、上限は展開後の長さに適用する。各ファイルの内容は最大 8 MiB。`expect` の `null` はファイルの不存在を表し、空の配列は長さ 0 のファイルを表す。たとえば `"expect":{"out.bin":[0,255]}` は NUL と 0xff の二バイトを検査する。反復形式で渡した内容は保存時・通常の照会時も同じ形式を保つ。文字列または配列で渡した内容は UTF-8 として有効なら文字列、それ以外なら整数配列で表す。同じバイト列の初期状態は同じ実行を共有する。`inputs` のパスとファイル名は、英数字で始まる 128 バイト以下の英数字・`.`・`_`・`-` の名前を使う。条件ごとの結果は `checks[].files` の `name` と `passed` に入り、終了コードと全ファイル条件が一致すると要求の `passed` が `true` になる。

ノードの型とフィールドは [SPG ノード](NODES.md) を参照。

## 定数からの引数抽出

`{"op":"extract_parameter","function":3,"literal":1,"name":"weight"}` は、指定関数に含まれる `i32` または `bool` の定数 1 個を引数にする。Kernel は型をその定数から取り、引数を末尾に追加し、元の定数 ID を新しい引数の読み取りに置き換える。同じ関数 ID を指すすべての呼び出し（再帰を含む）に従来値を追加する。各呼び出しの既存引数と評価順、他の同値の定数、関数・呼び出し・要求の ID は維持する。新しい呼び出しでは別の値を選べる。

操作には構造・型検査を通る作業版が必要。実行入口とモジュールの公開関数は `external_signature` で返す。その移行には外部契約についての判断が必要になる。関数外の定数は `literal_outside_function`、定数以外の式は `expected_literal` で返す。操作の前提が満たされなければ作業版は変化しない。

JSON Lines では `begin` の後に使用し、`parameter` と `updated_calls` を返す。MCP の `apply` と `deliver` の編集配列でも利用でき、応答の `refactorings` にこの 2 フィールドと編集位置 `edit` が入る。MCP の `apply` に `verify:true` を指定すると、確定前に保存済みの実行条件を検証する。新規 ID は引数と更新した各呼び出しで消費する。現実装はグラフ全体を検査・走査する。応答件数は呼び出し数によらず抽出操作あたり 1 件。

## 呼び出し時の引数条件

ライブラリの変更でも、JSON Lines の `commit` または MCP の `apply`・`deliver` に `call_policy` を付けると、Kernel が型・構造の検証後、保存前に呼び出し箇所を照合する。例えば下の条件は、関数 4 の第 2 引数について、関数 12 内からの呼び出しは -2、その他のすべての呼び出しは 3 を直接渡すことを要求する。

```json
{"function":4,"argument":1,"value":3,"exceptions":[{"caller":12,"value":-2}]}
```

`function` と `caller` は関数 ID、`argument` は変更後の 0 始まりの引数位置。`value` はその引数と同じ型の `i32` または `bool`。例外を省略すると全件に共通の値を使う。例外は実際に呼び出す関数を最大 32 個指定でき、同じ呼び出し元からの全箇所に適用する。

Kernel は変更前・変更後のグラフで対象関数への全呼び出しを列挙し、呼び出し ID と所属関数 ID の組が一致することを確認する。変更前に対象が 0 件なら `no_prior_calls`、呼び出しの追加・削除・所属変更は `call_sites_changed`。指定位置の定数値が違えば `call_literal_mismatch`、変数の読み取り、Hole、その他の式なら `call_literal_unknown`。失敗した引数条件では `call_policy_failed` に総検査数・不合格数が付き、最大 8 件の反例に引数ノード、呼び出し、所属関数の ID が付く。成功応答の `checked_calls` は照合した呼び出し件数。失敗した MCP 編集は全体を破棄し、JSON Lines の失敗は修正可能な作業版を保持する。

条件はその確定操作にだけ適用する。呼び出しの実行回数、分岐の到達可能性、他の引数の値、関数の結果や副作用は別途検証する。現在は両グラフを走査するため処理系の仕事はグラフ規模に応じて増える。
