# SPG ノード

ノードは `kind` を持つ JSON オブジェクト。型は文字列 `i32` または `bool`。ID は正の整数。スナップショットの `nodes` は JSON オブジェクトなので、キーのみ ID の十進文字列になる。ノードの契約の実装は [model.rs](../src/model.rs) にある。

リテラルや変数を読む式も含め、各包含ノードを使う位置は一つ。例えば `x + x` は二つの `read` ノードを作り、同じ変数 ID を参照する。関数呼び出しの関数 ID や、要求から実装への参照も共有できる。

| 役割 | `kind` | フィールド |
| --- | --- | --- |
| モジュール | `module` | `name`、`functions`（所属関数 ID 配列）、`exports`（公開する所属関数 ID 配列） |
| 関数 | `function` | `name`、`params`（ID 配列）、`body`（ブロック ID）、`returns`（型）、`result`（式 ID） |
| パラメータ | `parameter` | `name`、`ty` |
| ブロック | `block` | `statements`（ID 配列） |
| 文 | `let` | `name`、`ty`、`value`（式 ID） |
| 文 | `set` | `binding`（局所変数 ID）、`value`（式 ID） |
| 文 | `array` | `name`、`ty`（要素の型）、`elements`（初期化式 ID 配列） |
| 文 | `store_element` | `array`（配列宣言 ID）、`index`、`value`（式 ID） |
| 文 | `if` | `condition`（式 ID）、`then_block`、`else_block`（ブロック ID） |
| 文 | `while` | `condition`（式 ID）、`body`（ブロック ID） |
| 式 | `i32`、`bool` | `value`（整数または真偽値） |
| 式 | `read` | `binding`（パラメータまたは局所変数 ID） |
| 式 | `load_element` | `array`（配列宣言 ID）、`index`（式 ID） |
| 式 | `array_len` | `array`（配列宣言 ID） |
| 式 | `binary` | `op`（`add`、`subtract`、`multiply`、`less_than`、`equal`）、`left`、`right`（式 ID） |
| 式 | `call` | `function`（関数 ID）、`args`（式 ID 配列） |
| 式 | `hole` | `ty` |
| 要求 | `requirement` | `statement`（自然言語）、`targets`（実装ノード ID 配列）、任意の `exit_code`（0～255）、任意の `inputs`（入口の順序に対応する `i32` または `bool` の値配列。既定は空） |

ノードの意味と確定時の条件は [具体設計](DESIGN.md) に記す。
