# セッションと保存
<!-- authority: agent -->

JSON Lines の起動方法、応答、確定版の照合、基本操作。単発コマンドや MCP の仕様は [エージェント向け操作](AGENT_TOOLS.md)を参照。保存ファイルは [スナップショット形式](SNAPSHOTS.md) で扱う。

## 構造操作プロトコル

`mizume session <project.spg.json>` を起動し、標準入力から 1 行につき 1 個の JSON 要求を送る。標準出力に 1 行の JSON 応答を返し、セッションが続く間は次の要求を受け付ける。入出力は UTF-8。パスはプロセスの作業ディレクトリから解決する。ローカルで信頼できるクライアント向けのインターフェースである。

新しいプロジェクトのリビジョンは 0。最初の `commit` でファイルを保存する。状態を調べる最初の要求は `{"op":"inspect"}` とする。起動に失敗すると診断を 1 行返して終了する。EOF でセッションを閉じると作業版が破棄される。確定の応答を受け取れなかった場合は、開き直してリビジョンとノードを確認する。

成功応答は `{"ok":true,"result":...}`。失敗応答は `{"ok":false,"diagnostics":[...]}`。診断は `code`、`message`、該当すれば `node` を持つ。型不一致では `mismatch.expected` と `mismatch.actual` も返る。メッセージの文面は表示用で、クライアントの判定にはコードを使う。

MCP と `mizume call` は、通信経路で整数を区別できるように、`±(2^53−1)` を超える JSON の整数トークンを `inexact_json_integer` で拒否する。この範囲を超える `size` と `f64` のビット列の指定には十進文字列を使う。 [ECMAScript の安全な整数範囲](https://tc39.es/ecma262/multipage/numbers-and-dates.html#sec-number.issafeinteger)

`begin`、MCP の `apply`・`deliver` が前提とするリビジョンが違う場合、`stale_revision` に `revision.requested`（要求値）と `revision.current`（現在の確定値）が付く。編集は適用されない。クライアントは影響するノードや前回の確定応答を照合した上で、新しいリビジョンを指定できる。

### 保存時の照合とロック

開いたセッションの基準と保存済みのグラフが異なる場合、確定・発行を拒否して `saved_snapshot_changed` を返す。別の版が同じリビジョン番号を持つ場合も対象。切り替え後のグラフを確認してから編集を再開する。macOS と Linux ではファイルの識別情報、更新情報、バイト列の SHA-256 を照合する。読み込み時は、SPG に変換したバイト列のハッシュを保存ファイルから再取得した値と照合する。保存時は一時ファイルに書き込むバイト列からハッシュを計算する。同じサイズと時刻の書き換えも対象になり、整形などでバイト列が変わった場合は構造化した内容を比較する。同じ作業ツリーで並行書き込みが必要な場合は、外部操作も `.mizume.lock` に従うか、Git 作業ツリーを分ける。 [同じリビジョン番号で切り替える試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_preflight.py)

MCP は編集や発行の要求を処理する間だけ、同じ親ディレクトリの `.mizume.lock` を保持する。別の書き込み要求は `project_busy` を返す。照会はその接続が選んだ確定版を使い、他の接続の書き込み中も実行できる。保存済みの版が変わってから確定しようとすると `saved_snapshot_changed` を返す。保持した作業版があれば先に破棄し、`overview {"refresh":true}` で最新の保存版を取得する。保存版の内容が変わっていれば、保持していた事前検証も無効になる。JSON Lines の `session` は、終了まで書き込みロックを保持する。 [同じ作業先を開く試験](../../mizume/tests/session/mcp.rs)

別のセッションで確認した版に編集を限定する場合は、`overview` に `include_snapshot_sha256:true` を付け、応答の `revision` と `snapshot_sha256` を `apply` または `deliver` に渡す。番号が同じでも確定版全体の内容が異なれば `stale_snapshot` となり、編集や成果物の生成を始めない。 [グラフの SHA-256](SNAPSHOTS.md#保存と読み込み) は保存ファイルの表示に依存しない。保存中に外部から書き換わる場合は同じ照合とロックの条件が適用される。外部操作が同じロックを使わない場合は競合が残る。 [別のセッションでの再開を含む試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_preflight.py)

## 基本操作

| `op` | フィールド | 成功結果・動作 |
| --- | --- | --- |
| `inspect` | 任意の `view`、任意の `node` | スナップショット全体、または指定 ID の `revision`、`id`、`node`。 |
| `check` | 任意の `view` | `diagnostics` と `holes`。Hole は `node`、`ty`、参照候補の ID 配列 `bindings`、呼び出し候補の ID 配列 `functions` を持つ。 |
| `begin` | `revision` | 肯定応答の時点で、指定した確定リビジョンの作業版を作成。 |
| `insert` | `node` | 新しい `id` を割り当てる。 |
| `replace` | `id`、`node` | ID を保持して置換する。同じ役割のノードを指定する。 |
| `remove` | `id` | 指定したノードを削除する。 |
| `scaffold_sum_match` | `hole`、`binding` | 直和型の束縛から全種類の分岐を作り、各分岐の結果の Hole と内容を読む束縛の ID を返す。 |
| `extend_sum` | `sum`、`name`、任意の `payload` と `reuse` | 種類を追加し、参照する全分岐を一括更新する。 |
| `set_requirement_retained` | `id`, `retained` | 要求の保持を設定・解除する。 |
| `set_entry` | `entry` | 関数 ID を指定する。解除は `null`。 |
| `diff` | 任意の `base` | ID を昇順の `added`、`removed`、`updated` で返す。入口が変われば `entry.before` と `entry.after` を返す。 |
| `commit` | 任意の `call_policy` | 作業版を検証して保存し、新しい `revision` を返す。 |
| `rollback` | なし | 作業版を破棄する。 |
| `compile` | `output`、任意の `artifact`（既定は `executable`。ほかに `dylib`、`object`、`static_archive`、`c_header`、`c_import_header`） | 確定版の `revision`、生成先 `output`、`status:"built"` を返す。出力先ディレクトリは事前に用意し、ファイル名は空いているものを指定する。 |
| `verify` | なし | 確定版の `revision`、`execution`、`checks`、手動確認の要求 ID 配列 `manual` を返す。入力またはファイル条件がある実行では `runs` を含む。 |

`inspect` と `check` の `view` は `committed`（既定）または `draft`。`check` は対象を解析できた場合、検証上の問題があっても応答の `ok` は `true` とし、`result.diagnostics` に問題を返す。包含関係をたどれない場合は壊れた辺の診断を返し、到達不能なノードの診断は包含関係が整った時点で行う。

一つの JSON Lines セッションが保持する作業版は一つ。作業版を開いている間に `begin` を呼ぶと `transaction_active` を返す。`commit` が検査や保存で失敗した場合は作業版を保つ。修正して再試行するか、`rollback` で破棄できる。

編集には作業版が必要。挿入や置換を組み合わせて親子関係と参照を接続する。`remove` と `replace` は単一ノードを操作し、不要になる子や参照も編集側で更新する。`diff` は既定で確定版から作業版への差分を返す。`base` に同じプロジェクトの過去のスナップショットのパスを指定すると、その版から現在の確定版への差分を返す。

`scaffold_sum_match` は、結果の型が決まった Hole と、その位置から読み取れる直和型の束縛を指定する。`mizume call` やMCP では `apply` の一件に `{"op":"scaffold_sum_match","hole":10,"binding":5}` を渡す。応答の `refactorings[].arms` には種類の ID `variant`、置換する `result`、内容を持つ種類では `binding` が並ぶ。分岐には元の Hole と同じ型を要求する。元の ID を保持し、範囲外の束縛による作成は取り消す。到達する Hole が残る間はネイティブ成果物の発行を拒否する。 [直和型の規則](DESIGN.md#直和型と全分岐の検査)

`extend_sum` を使うと、一つのプロジェクト内で指定の直和型を判定する `match_sum` をまとめて更新できる。`reuse` に同じ内容型の既存種類を指定すると、その種類の分岐を追加した種類も共有する。省略すると各分岐に結果の型が付いた Hole を作る。応答の `refactorings[]` に `sum`、追加した `variant`、`updated_matches` と `created_holes` の件数が入る。他の契約も通常どおり検証する。[一括更新の比較試験の概要](https://github.com/rvo-jp/Mizume/blob/241cf77cdd19e26460d378bbfbf6a763d0a9f710/docs/PROTOCOL.md#構造操作プロトコル)・[試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_sum_values.py)

`verify` は終了コードの条件があれば確定版を一度生成し、`inputs` または `argv` と `files.setup` の組ごとに独立した一時ディレクトリで実行する。ネイティブ試験の実時間の上限は、プロセスごとに標準で 2 秒。環境変数 `MIZUME_NATIVE_TIMEOUT_MS` に 1 以上のミリ秒（32 ビット符号なし整数）を指定すると、`verify`、検証付きの `apply`、`deliver` などに同じ上限が適用される。Z3 の照合には各プロセスに実時間2秒の上限と探索量の上限を適用する。探索量は原則1,000万で、事後条件の優先戦術では300万とし、判定不能の応答 `unknown` を受けた場合は別の戦術を試す。探索量の上限で判定できない場合と実時間に達した場合は、どちらも前提を証明したと扱わない。要求ごとに `requirement`、`expected`、`passed` を返す。入力またはファイル条件があれば、`runs` に `inputs` と `execution` が並び、各チェックの `run` は対応する 0 始まりの位置を示す。`argv` を使う実行では `runs` に `argv` も入る。引数・ファイル・ストリームの条件がなく、`argv` を指定しない場合はトップレベルの `execution` に結果が入る。`execution.status` は `exited`、`terminated`、`timed_out` のいずれか。`function_checks` は公開関数の戻り値を検査した結果。ネイティブ試験の件数は両配列の合計（省略時は 0）。保存した委譲条件の成立は `structural` の要求 ID に示す。 [上限の検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/NATIVE_DEADLINES.md#ソルバーの上限を探索量と実時間で管理する)

要求の `inputs` は終了コード条件または関数の戻り値条件と一緒に指定する。終了コード条件で入口が選択済みなら、確定時に入力の個数と型が入口に一致するか検証する。引数を取る入口で個数違いによる終了コード `64` を期待する場合は、個数の異なる `inputs` を保存できる。その実行は `runs` に記録される。コマンドライン表現は [具体設計](DESIGN.md#ネイティブ入口) を参照。

ファイルを検証する要求は `files.setup` で実行前のファイルを、`files.expect` で実行後の期待値を指定できる。ファイル内容は UTF-8 文字列、0～255 の整数配列、または同じ 1 バイトを繰り返す `{"byte":128,"count":1048576}` の形で指定する。反復の `byte` は 0～255 の整数、`count` は 0 以上の整数で、上限は展開後の長さに適用する。各ファイルの内容は最大 8 MiB。`expect` の `null` はファイルの不存在を表し、空の配列は長さ 0 のファイルを表す。たとえば `"expect":{"out.bin":[0,255]}` は NUL と 0xff の二バイトを検査する。反復形式で渡した内容は保存時・通常の照会時も同じ形式を保つ。文字列または配列で渡した内容は UTF-8 として有効なら文字列、それ以外なら整数配列で表す。同じバイト列の初期状態は同じ実行を共有する。`inputs` のパスとファイル名は、ASCII 英数字で始まる 128 バイト以下の ASCII 英数字・`.`・`_`・`-` の名前を使う。条件ごとの結果は `checks[].files` の `name` と `passed` に入り、終了コードと全ファイル条件が一致すると要求の `passed` が `true` になる。

`invalid_fixture_name` は要求のノード ID と `fixture` を返す。`fixture.field` は `inputs`、`files.setup`、`files.expect` のいずれかで、`inputs` では 0 始まりの `index` も返る。`name_prefix` は問題の名前の先頭 32 Unicode スカラー値まで、`byte_length` は名前全体の UTF-8 バイト数。各フィールドで最初の不正名を報告する。同じ診断が MCP の一括編集でも返る。

ノードの型とフィールドは [SPG ノード](NODES.md) を参照。
