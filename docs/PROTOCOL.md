# 構造操作プロトコル

`coctra session <project.spg.json>` を起動し、標準入力から 1 行につき 1 個の JSON 要求を送る。標準出力に 1 行の JSON 応答を返し、セッションが続く間は次の要求を受け付ける。入出力は UTF-8。パスはプロセスの作業ディレクトリから解決する。ローカルで信頼できるクライアント向けのインターフェースである。

新しいプロジェクトのリビジョンは 0。最初の `commit` でファイルを保存する。状態を調べる最初の要求は `{"op":"inspect"}` とする。起動に失敗すると診断を 1 行返して終了する。EOF でセッションを閉じると作業版が破棄される。確定の応答を受け取れなかった場合は、開き直してリビジョンとノードを確認する。

成功応答は `{"ok":true,"result":...}`。失敗応答は `{"ok":false,"diagnostics":[...]}`。診断は `code`、`message`、該当すれば `node` を持つ。型不一致では `mismatch.expected` と `mismatch.actual` も返る。メッセージの文面は表示用で、クライアントの判定にはコードを使う。

| `op` | フィールド | 成功結果・動作 |
| --- | --- | --- |
| `inspect` | 任意の `view`、任意の `node` | スナップショット全体、または指定 ID の `revision`、`id`、`node`。 |
| `check` | 任意の `view` | `diagnostics` と `holes`。Hole は `node`、`ty`、参照候補の ID 配列 `bindings`、呼び出し候補の ID 配列 `functions` を持つ。 |
| `begin` | `revision` | 肯定応答の時点で、指定した確定リビジョンの作業版を作成。 |
| `insert` | `node` | 新しい `id` を割り当てる。 |
| `replace` | `id`、`node` | ID を保持して置換する。同じ役割のノードを指定する。 |
| `remove` | `id` | 指定したノードを削除する。 |
| `set_entry` | `entry` | 関数 ID を指定する。解除は `null`。 |
| `diff` | 任意の `base` | ID を昇順の `added`、`removed`、`updated` で返す。入口が変われば `entry.before` と `entry.after` を返す。 |
| `commit` | なし | 作業版を検証して保存し、新しい `revision` を返す。 |
| `rollback` | なし | 作業版を破棄する。 |
| `compile` | `output` | 確定版の `revision` と生成先 `output` を返す。出力先ディレクトリは事前に用意し、ファイル名は空いているものを指定する。 |
| `verify` | なし | 確定版の `revision`、`execution`、`checks`、手動確認の要求 ID 配列 `manual` を返す。 |

`inspect` と `check` の `view` は `committed`（既定）または `draft`。`check` は対象を解析できた場合、検証上の問題があっても応答の `ok` は `true` とし、`result.diagnostics` に問題を返す。包含構造が不整合な場合は構造診断を先に返す。

編集には作業版が必要。挿入や置換を組み合わせて親子関係と参照を接続する。`remove` と `replace` は単一ノードを操作し、不要になる子や参照も編集側で更新する。`diff` は既定で確定版から作業版への差分を返す。`base` に同じプロジェクトの過去のスナップショットのパスを指定すると、その版から現在の確定版への差分を返す。

`verify` は終了コードの条件があれば確定版を生成して 1 回実行し、要求ごとに `requirement`、`expected`、`passed` を返す。`execution.status` は `exited`、`terminated`、`timed_out` のいずれか。実行時間の上限は 2 秒。終了コードの条件がなければ `execution` は `null`。条件を満たしたかどうかは `passed` で判定する。`compile` は実行ファイルを生成し、`verify` は受け入れ検証を行う。

## ノード

ノードは `kind` を持つ JSON オブジェクト。型は文字列 `i32` または `bool`。ID は正の整数。スナップショットの `nodes` は JSON オブジェクトなので、キーのみ ID の十進文字列になる。ノードの契約の実装は [model.rs](../src/model.rs) にある。

| 役割 | `kind` | フィールド |
| --- | --- | --- |
| 関数 | `function` | `name`、`params`（ID 配列）、`body`（ブロック ID）、`returns`（型）、`result`（式 ID） |
| パラメータ | `parameter` | `name`、`ty` |
| ブロック | `block` | `statements`（ID 配列） |
| 文 | `let` | `name`、`ty`、`value`（式 ID） |
| 文 | `set` | `binding`（局所変数 ID）、`value`（式 ID） |
| 文 | `if` | `condition`（式 ID）、`then_block`、`else_block`（ブロック ID） |
| 文 | `while` | `condition`（式 ID）、`body`（ブロック ID） |
| 式 | `i32`、`bool` | `value`（整数または真偽値） |
| 式 | `read` | `binding`（パラメータまたは局所変数 ID） |
| 式 | `binary` | `op`（`add`、`subtract`、`multiply`、`less_than`、`equal`）、`left`、`right`（式 ID） |
| 式 | `call` | `function`（関数 ID）、`args`（式 ID 配列） |
| 式 | `hole` | `ty` |
| 要求 | `requirement` | `statement`（自然言語）、`targets`（実装ノード ID 配列）、任意の `exit_code`（0～255） |

ノードの意味と確定時の条件は [具体設計](DESIGN.md) に記す。
