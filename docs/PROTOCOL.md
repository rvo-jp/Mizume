# 構造操作プロトコル
<!-- authority: agent -->

`mizume session <project.spg.json>` を起動し、標準入力から 1 行につき 1 個の JSON 要求を送る。標準出力に 1 行の JSON 応答を返し、セッションが続く間は次の要求を受け付ける。入出力は UTF-8。パスはプロセスの作業ディレクトリから解決する。ローカルで信頼できるクライアント向けのインターフェースである。

新しいプロジェクトのリビジョンは 0。最初の `commit` でファイルを保存する。状態を調べる最初の要求は `{"op":"inspect"}` とする。起動に失敗すると診断を 1 行返して終了する。EOF でセッションを閉じると作業版が破棄される。確定の応答を受け取れなかった場合は、開き直してリビジョンとノードを確認する。

成功応答は `{"ok":true,"result":...}`。失敗応答は `{"ok":false,"diagnostics":[...]}`。診断は `code`、`message`、該当すれば `node` を持つ。型不一致では `mismatch.expected` と `mismatch.actual` も返る。メッセージの文面は表示用で、クライアントの判定にはコードを使う。

MCP と `mizume call` は、通信経路で整数を区別できるように、`±(2^53−1)` を超える JSON の整数トークンを `inexact_json_integer` で拒否する。この範囲を超える `size` と `f64` のビット列の指定には十進文字列を使う。 [ECMAScript の安全な整数範囲](https://tc39.es/ecma262/multipage/numbers-and-dates.html#sec-number.issafeinteger)

`begin`、MCP の `apply`・`deliver` が前提とするリビジョンが違う場合、`stale_revision` に `revision.requested`（要求値）と `revision.current`（現在の確定値）が付く。編集は適用されない。クライアントは影響するノードや前回の確定応答を照合した上で、新しいリビジョンを指定できる。

開いたセッションの基準と保存済みのグラフが異なる場合、確定・発行を拒否して `saved_snapshot_changed` を返す。別の版が同じリビジョン番号を持つ場合も対象。切り替え後のグラフを確認してから編集を再開する。macOS と Linux ではファイルの識別情報、更新情報、バイト列の SHA-256 を照合する。読み込み時は、SPG に変換したバイト列のハッシュを保存ファイルから再取得した値と照合する。保存時は一時ファイルに書き込むバイト列からハッシュを計算する。同じサイズと時刻の書き換えも対象になり、整形などでバイト列が変わった場合は構造化した内容を比較する。同じ作業ツリーで並行書き込みが必要な場合は、外部操作も `.mizume.lock` に従うか、Git 作業ツリーを分ける。 [同じリビジョン番号で切り替える試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_preflight.py)

MCP は編集や発行の要求を処理する間だけ、同じ親ディレクトリの `.mizume.lock` を保持する。別の書き込み要求は `project_busy` を返す。照会はその接続が選んだ確定版を使い、他の接続の書き込み中も実行できる。保存済みの版が変わってから確定しようとすると `saved_snapshot_changed` を返す。保持した作業版があれば先に破棄し、`overview {"refresh":true}` で最新の保存版を取得する。保存版の内容が変わっていれば、保持していた事前検証も無効になる。JSON Lines の `session` は、終了まで書き込みロックを保持する。 [同じ作業先を開く試験](../mizume/tests/session/mcp.rs)

別のセッションで確認した版に編集を限定する場合は、`overview` に `include_snapshot_sha256:true` を付け、応答の `revision` と `snapshot_sha256` を `apply` または `deliver` に渡す。番号が同じでも確定版全体の内容が異なれば `stale_snapshot` となり、編集や成果物の生成を始めない。SHA-256 の対象は Kernel が読み込んだ構造化データで、保存ファイルの空白やキー順の変更は同じ版として扱う。保存中に外部から書き換わる場合は、以下の保存時の照合に従う。 [別のセッションでの再開を含む試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_preflight.py)

### 保存内容を照合する費用

Debian aarch64 では、同じサイズで元の更新時刻に戻した書き換えが同じ変更時刻も持ち、時刻による照合をすり抜けた。時刻を同一にする条件を明示した回帰テストで、内容照合が変更を検出し、既存ファイルを保持することを確認した。

macOS arm64 では、接続を開いて整数一つの変更を確定する時間が、約0.38 MBで16.8→21.0 ms、3.92 MBで79.2→127.2 ms、9.93 MBで210.9→348.0 msだった。各条件を順序を交互に7回測った中央値で、編集応答と保存後のハッシュは一致した。接続開始と確定で行う読み取りを減らす際も、内容の変更を検出できる条件を維持する。 [測定](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/snapshot-content-guard/results.json)

同じ9.93 MBのファイルをキャッシュに載せてから、処理系と同じ `sha2` で読みながら SHA-256 を計算すると30.2 ms、8 KiBずつ読み取るだけで1.0 msだった。Python の `hashlib.file_digest` で4.7 msとなり、ハッシュは一致した。各20回の中央値で、この環境ではハッシュの実装も主要な費用だった。 [費用の内訳](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/snapshot-content-guard/hash-probe.json)

同じ SHA-256 を計算する RustCrypto の実装を更新し、解析に実際に使ったバイト列を保存版の識別に結び付けた。macOS arm64 で約9.93 MBの SPG を開いて一件を照会する時間は191.1→143.1 ms、整数一つの編集を確定する時間は327.1→230.9 msだった。各条件の順序を交互にして8回測った中央値。照会応答と保存後の SHA-256 は両版で一致し、最大メモリ使用量は約54 MiBだった。SHA-256 の実装を維持したまま読み書きとハッシュ計算をまとめる試作では、同規模の編集時間は318.2→316.7 msだった。 [各試行](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/snapshot-content-guard/sha-backend.json)・[RustCrypto の実装](https://docs.rs/sha2/0.11.2/sha2/)

当時の再現コードを参照する。 [graph_memory](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/graph_memory.py)

### 保存直前に外部から変更する場合

macOS arm64 で、現行の照合が終わってから置換するまでの間に外部操作を入れた。`git switch`、`git restore --worktree`、ファイルへの直接書き込みはそれぞれ成功したが、Mizume の確定で同じ作業ツリーの変更が上書きされた。Git の `index.lock` を使うと切り替えと復元は止まったが、作業ツリーだけへの `git apply` は同じ位置に書き込めた。外部操作が `.mizume.lock` に従う場合は稼働中のセッションを検知し、別の Git 作業ツリーを使う場合は両側の変更を保持した。各条件は独立に3回繰り返した。 [結果](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/snapshot-write-race/results.json)

macOS のファイル名を交換する操作は、置換で取り除かれるファイルを受け取れる。ただし交換で inode の変更時刻も更新され、外部プロセスが開いたままの元のファイルへ書き続けることも確認した。パスを交換するだけで外部書き込み全般との競合を防ぐことはできない。 [Apple の交換 API](https://github.com/apple-oss-distributions/Libc/blob/main/include/unistd.h)・[Linux の交換 API](https://www.man7.org/linux/man-pages/man2/renameat2.2.html)

再現用のビルドでは、`Store::save` の `current_version` の照合直後に、環境変数 `MIZUME_STORE_TEST_BARRIER` が指すディレクトリへ `ready` を作り、`continue` を最大5秒待つ処理を入れる。通常の処理系には待機を追加しない。

当時の再現コードを参照する。 [store_race](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/store_race.py)

`invalid_fixture_name` は要求のノード ID と `fixture` を返す。`fixture.field` は `inputs`、`files.setup`、`files.expect` のいずれかで、`inputs` では 0 始まりの `index` も返る。`name_prefix` は問題の名前の先頭 32 Unicode スカラー値まで、`byte_length` は名前全体の UTF-8 バイト数。各フィールドで最初の不正名を報告する。同じ診断が MCP の一括編集でも返る。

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

編集には作業版が必要。挿入や置換を組み合わせて親子関係と参照を接続する。`remove` と `replace` は単一ノードを操作し、不要になる子や参照も編集側で更新する。`diff` は既定で確定版から作業版への差分を返す。`base` に同じプロジェクトの過去のスナップショットのパスを指定すると、その版から現在の確定版への差分を返す。

`scaffold_sum_match` は、結果の型が決まった Hole と、その位置から読み取れる直和型の束縛を指定する。`mizume call` やMCP では `apply` の一件に `{"op":"scaffold_sum_match","hole":10,"binding":5}` を渡す。応答の `refactorings[].arms` には種類の ID `variant`、置換する `result`、内容を持つ種類では `binding` が並ぶ。分岐には元の Hole と同じ型を要求する。元の ID を保持し、範囲外の束縛による作成は取り消す。到達する Hole が残る間はネイティブ成果物の発行を拒否する。 [直和型の規則](DESIGN.md#直和型と全分岐の検査)

`extend_sum` を使うと、一つのプロジェクト内で指定の直和型を判定する `match_sum` をまとめて更新できる。`reuse` に同じ内容型の既存種類を指定すると、その種類の分岐を追加した種類も共有する。省略すると各分岐に結果の型が付いた Hole を作る。応答の `refactorings[]` に `sum`、追加した `variant`、`updated_matches` と `created_holes` の件数が入る。他の契約も通常どおり検証する。200個の分岐を持つ試験では一操作と202件の明示編集が同じグラフを作り、元の200件と新しい種類の4件をネイティブ実行で確認した。 [試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_sum_values.py)

`verify` は終了コードの条件があれば確定版を一度生成し、`inputs` または `argv` と `files.setup` の組ごとに独立した一時ディレクトリで実行する。ネイティブ試験の実時間の上限は、プロセスごとに標準で 2 秒。環境変数 `MIZUME_NATIVE_TIMEOUT_MS` に 1 以上のミリ秒（32 ビット符号なし整数）を指定すると、`verify`、検証付きの `apply`、`deliver` などに同じ上限が適用される。Z3 の照合には各プロセスに実時間2秒の上限と探索量の上限を適用する。探索量は原則1,000万で、事後条件の優先戦術では300万とし、判定不能の応答 `unknown` を受けた場合は別の戦術を試す。探索量の上限で判定できない場合と実時間に達した場合は、どちらも前提を証明したと扱わない。要求ごとに `requirement`、`expected`、`passed` を返す。入力またはファイル条件があれば、`runs` に `inputs` と `execution` が並び、各チェックの `run` は対応する 0 始まりの位置を示す。`argv` を使う実行では `runs` に `argv` も入る。引数・ファイル・ストリームの条件がなく、`argv` を指定しない場合はトップレベルの `execution` に結果が入る。`execution.status` は `exited`、`terminated`、`timed_out` のいずれか。`function_checks` は公開関数の戻り値を検査した結果。ネイティブ試験の件数は両配列の合計（省略時は 0）。保存した委譲条件の成立は `structural` の要求 ID に示す。 [上限の検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/NATIVE_DEADLINES.md#ソルバーの上限を探索量と実時間で管理する)

要求の `inputs` は終了コード条件または関数の戻り値条件と一緒に指定する。終了コード条件で入口が選択済みなら、確定時に入力の個数と型が入口に一致するか検証する。引数を取る入口で個数違いによる終了コード `64` を期待する場合は、個数の異なる `inputs` を保存できる。その実行は `runs` に記録される。コマンドライン表現は [具体設計](DESIGN.md#ネイティブ入口) を参照。

ファイルを検証する要求は `files.setup` で実行前のファイルを、`files.expect` で実行後の期待値を指定できる。ファイル内容は UTF-8 文字列、0～255 の整数配列、または同じ 1 バイトを繰り返す `{"byte":128,"count":1048576}` の形で指定する。反復の `byte` は 0～255 の整数、`count` は 0 以上の整数で、上限は展開後の長さに適用する。各ファイルの内容は最大 8 MiB。`expect` の `null` はファイルの不存在を表し、空の配列は長さ 0 のファイルを表す。たとえば `"expect":{"out.bin":[0,255]}` は NUL と 0xff の二バイトを検査する。反復形式で渡した内容は保存時・通常の照会時も同じ形式を保つ。文字列または配列で渡した内容は UTF-8 として有効なら文字列、それ以外なら整数配列で表す。同じバイト列の初期状態は同じ実行を共有する。`inputs` のパスとファイル名は、英数字で始まる 128 バイト以下の英数字・`.`・`_`・`-` の名前を使う。条件ごとの結果は `checks[].files` の `name` と `passed` に入り、終了コードと全ファイル条件が一致すると要求の `passed` が `true` になる。

ノードの型とフィールドは [SPG ノード](NODES.md) を参照。

## ヘルプと名前付きオプションを持つ実行入口

```json
{"kind":"command_line","entry":52,"choice":{"parameter":12,"option":"--format","when_false":"csv","when_true":"tsv"},"help":"Usage: delimited-check --format csv|tsv INPUT\n"}
```

`entry` は選択した実行入口の ID、`choice.parameter` はその入口の `bool` 仮引数の ID。オプションは `--` で始め、二つのラベルは異なる値にする。名前・ラベルには ASCII 英数字と `-` を使用できる。`--help` は予約されている。宣言は一つまで。 [引数の処理](DESIGN.md#ネイティブ入口)

`choice.default` に真偽値を指定すると、オプションの省略時に使う。`choice` を省略すると、ヘルプと位置引数の解析だけを使う。この場合、入口に真偽値の仮引数を加える必要はない。検索条件のような位置引数には `byte_view` を使い、受け取ったバイトを読み取り用に借りられる。

選択型の仮引数には `"choice":{"parameter":12,"option":"--emit","default_variant":26}` の形を使う。変種名が受け付ける値になり、入口は選択型の値を受け取る。既定の変種は仮引数の選択型に属する ID を指定する。既定を指定しない場合はオプションを必須とする。

保存する実行条件では `inputs` に代えて `argv` を使う。たとえば `"argv":["--format","csv","input.csv"]` は実行ファイルに三つの引数をその順で渡す。`"argv":[]` で引数なしの呼び出しを検査できる。引数の形式違反とヘルプも検査対象にできる。実行例に使用できるパスは、試験専用の一時作業ディレクトリとその直下のファイル。引数 `.` でそのディレクトリ自身を指定できる。`argv` の要素にパス区切り、NUL、単独の `..` がある場合は、確定時に拒否する。

`command_line.parsers` に `{"parameter":14,"function":51,"success":42}` のような宣言を置くと、その位置引数のバイト列を関数51へ読み取り専用のビューとして渡す。結果の直和型の42が選ばれた場合は、その内容を引数14として入口へ渡す。ほかの種類では終了値64と使用法を返す。関数は `byte_view` を一つ取り、成功の内容が仮引数の型と一致し、必ず停止する外部作用のない計算であることを検査する。同じ位置を二度指定したり、名前付きオプションに変換を指定したりすることはできない。 [二つの数値引数の例](../apps/line-slice/README.md)

## 標準出力と標準エラーを照合する

実行条件の `streams` に `stdout`、`stderr` の一方または両方を指定する。値は UTF-8 テキスト、バイトの配列、または `{"byte":65,"count":3}`。空文字は出力が0バイトである条件を表す。各出力は改行を含めてバイト単位で比較する。終了値、ファイル条件、指定した出力をすべて満たす候補を発行できる。

```json
{"kind":"requirement","statement":"成功時は一行の結果を返す","targets":[52],"retained":true,"exit_code":0,"streams":{"stdout":"ok\n","stderr":""}}
```

同じ入力と初期ファイルを使う条件は一つの実行を共有する。照合で保持する出力は各ストリームの最長の期待値に超過判定用の1バイトを加えた範囲。違反したストリーム名を `failed_streams` に返す。承認版を基準にした発行では旧版の保存条件も照合する。

## 型付きの値を JSON の一行にする

`append_json_line` の `buffer` にバイトバッファの束縛、`fields` に書き出す項目を順に指定する。

```json
{"kind":"append_json_line","buffer":43,"fields":[{"name":"count","value":12},{"name":"byte","value":14,"when":16},{"name":"detail"}]}
```

`value` は `i32`、`size`、`bool`、列挙型の式。列挙値と項目名は必要なエスケープを適用した文字列になる。同じ名前は使えない。`when` は真偽値の式で、偽のときは `value` を評価せず `null` を書く。`value` の省略も `null` を書く。末尾に LF を付けてバッファへ追加する。出力先のストリームは `write_stream` で選ぶ。 [二つのファイル CLI の実測](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/file-reports/results.json)

## 別の SPG からモジュールを取り込む

`import_module` は同じプロジェクトディレクトリにある別の `.spg.json` から、一つのモジュールと、その関数・型が参照する依存モジュールを構造編集として取り込む。 `begin` と `commit` の間か、`apply` の `edits` に含める。`sha256` は小文字の16進数。既定の `scope:"snapshot"` はファイル全体を照合する。`scope:"module"` は、選択したモジュールを取り込む際に使うノードの内容と ID を照合する。ここには参照する型と依存モジュールも含まれる。別のモジュールの編集、スナップショットの整形やリビジョン番号はモジュールのハッシュに影響しない。 [コンポーネントの指定例](../apps/delimited-check/checker.component.json)

`mizume call text.spg.json overview '{"view":"module_pin","module":"delimited"}'` で保存版を照会できる。返る `scope` と `sha256` を依存先の指定に使う。指定した依存範囲が変わると `module_snapshot_changed` を返す。

別モジュールからは公開関数を参照できる。参照先のモジュールが同じスナップショットにあれば一緒に取り込む。すでに同名の依存があれば、固定した構造と一致する場合にその ID を使う。所属先のない関数、外部Cの境界、未完成の式を参照すると拒否する。取り込むノードには利用先の新しい ID を割り当て、参照も対応する ID に付け直す。応答の `imported_module.exports` に公開名と関数 ID を返す。既存の確定版と同名のモジュールがある場合は編集を拒否する。元の SPG に保存された実行入口や試験条件は元のプロジェクトで管理する。

### 取り込んだモジュールを更新する

`update_module` は `module` に名前を指定し、`from` と `to` にそれぞれ `snapshot`、`sha256`、必要な場合は `scope` を渡す。ローカルのモジュールを旧版の構造と照合し、参照の対応をたどって利用先の ID を復元する。一致しない場合は `module_base_mismatch` で拒否する。Git で管理した過去の版から旧スナップショットを取り出せる。

同じ元 ID と役割を保つノードは利用先の ID を維持する。モジュールと既存の公開関数は元 ID・名前・署名を保つ。公開署名に現れるレコードは、両版で同じモジュールが表現を所有する場合に内部レイアウトを変更できる。従来の型を初めて非公開にする版では、レイアウトを維持したまま所有を指定し、現在の利用先がフィールドにアクセスしていないことを確定時の型検査で確認する。

更新対象から参照が消えた依存モジュールも残す。他の利用側が共有できるため。更新時に既存の依存を別の版へ置き換えることは拒否する。依存そのものを更新する場合は、それを `module` に指定する。

返り値の `updated_module` はモジュール ID、公開名と利用先 ID の対応、再利用・削除したノード数を含む。実行結果の保持は、保存条件を使う `deliver` または検証付きの `apply` で確認する。 [共有依存と利用側の検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/files/test_delimited_check.py)

### 依存モジュールからコンポーネントを組み立てる

`{"op":"assemble_component","component":"checker.component.json"}` を編集に指定する。コンポーネントのファイルを対象 SPG と同じディレクトリに置く。形式は `format:1`、依存を並べた任意の `dependencies`、ノード ID と構造化ノードの対応表 `nodes`、任意の `entry`。指定した入口を実行入口にする。入口を省略した場合は、組み立て前の入口を引き継ぐ。

各依存には `module`、`source`（`snapshot`、`sha256`、任意の `scope`）、外部参照の `bindings` を置く。同名のモジュールが組み立て先にある場合は、固定したスナップショットと構造が一致することを確認して再利用する。外部の公開関数、戻り値のレコード型、公開レコードのフィールドをそれぞれ `function`、`return_record`、`return_field` で指定する。フィールドはその宣言名を使う。関数が列挙型を返す場合は `return_choice` で型、`return_variant` で種類の名前を束縛できる。 公開レコードのフィールドが列挙型の場合は両方に `field` を指定して、フィールドの型から選ぶ。表現が非公開の型は型として束縛できる。内部フィールドを選ぶ束縛は拒否する。 直和型を返す関数には `return_sum` で型の ID、`return_variant` で種類の ID を結び付けられる。後者には公開された種類の `name` を指定する。

コンポーネントの ID はファイル内で一意。ローカルのノードと宣言した外部参照だけを指す。取り込み先の割り当てと無関係なので、同じ公開名・型を持つ新版を使う場合は依存の指定を更新すればよい。未解決の参照や束縛があれば、編集途中の SPG も変更せずに診断を返す。通常の確定・発行時に全体の型と保持条件も検証する。 [実用例の全ノードと束縛](../apps/delimited-check/checker.component.json)

## C および C++ 向けヘッダーを生成する

`build` またはセッションの `compile` に `artifact:"c_header"` を渡すと、`c_export` の一覧から C17・C++17 向けの `.h` を生成する。利用側はこのヘッダーをインクルードして動的ライブラリや `.o` とリンクできる。`artifact:"dylib"` の出力名は macOS では `.dylib`、GNU/Linux では `.so` または `.so.1` などの数値付き名を使う。`artifact:"c_import_header"` は `c_import` の一覧を使い、外部アダプターのビルド時に `-include` などで読み込ませる。外部の定義が異なる型を宣言すると、C/C++ コンパイラが矛盾を報告する。例えば、`const_bytes` の 1 引数は `const void *, size_t` に展開する。

ヘッダーは確定版の宣言から生成する。実装の Hole を解決する前や、依存アーカイブを用意する前にも生成できる。生成時に C17 と C++17 の構文を Clang で照合し、予約語やマクロと衝突した宣言は `invalid_c_header` を返す。バイナリだけが入ったアーカイブの型や、外部関数の実行時の効果は、ヘッダーからは確認できない。 [C ABI のデータモデル](DESIGN.md#c-から呼べる動的ライブラリ)・[C と C++ の利用側の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_byte_view.py)

### 外部 C が更新するバイト長

バイト引数の長さを C 関数が更新する場合、`c_import.result` で `record`、C 戻り値の `returned` フィールド、`lengths` を指定する。`lengths` の各要素は引数位置 `parameter` と更新後の `size` フィールド `field` を指定する。少なくとも一つのバイト引数を指定し、同じ位置やフィールドを繰り返さない。対応するレコードや型が一致しない場合は `invalid_c_import_result` を返す。 [宣言形式](NODES.md)

指定した長さは各ビューの長さで初期化し、独立した `size_t *` で渡す。指定しないバイト引数は長さを値で渡す。`const_u8_bytes` と `mutable_u8_bytes` のデータポインタは `const uint8_t *` と `uint8_t *` で、SPG の借用型は `byte_view` と `byte_output`。C の戻り値を含むレコードは `unsafe_c_call` 一回で取得し、同じ呼び出しの出力バイトと照合できる。C が返した長さは観測値で、元のビューの容量を変更しない。 [型・幅・出力を照合する試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_archive.py)

空のバイト引数でも C 実装が非ヌルのアドレスを求める場合、`c_import.non_null_empty` に 0 始まりの引数位置を列挙する。長さが 0 でアドレスがヌルの場合、Kernel はその呼び出し中だけ有効な 1 バイトの領域のアドレスを渡す。長さは 0 のまま渡し、空の範囲を読み書きする権限は増えない。既に非ヌルのアドレスはそのまま渡す。同じ位置を繰り返したり、バイト引数以外を指定したりすると `invalid_c_empty_pointer_policy` になる。 [ゼロ長での照合](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_archive.py)

### C の引数の順序と長さの幅を指定する

`c_import.layout.arguments` では、`signature.params` の各論理引数から、C が受け取る引数を順に指定する。スカラーは `{"part":"value","parameter":1}`、バイト引数は同じ位置について `address` と `length` を各一回指定する。借用する資源のポインタには `{"part":"resource"}` を使う。型に合わない部品、部品の重複や欠落は `invalid_c_argument_layout` になる。`const_char_bytes` と `mutable_char_bytes` は `const char *` と `char *` を使い、SPG では従来のバイトビューを受け取る。

`length` は既定の `size_t` または、C が長さを更新する場合の `size_t *` に展開する。値で受け取る長さに `"encoding":"i32"` を指定すると、Kernel は `INT32_MAX` を超える長さを確認する。超過時は SPG の引数評価後に C 呼び出しを省略し、`layout.on_overflow` で指定した型付きスカラーを返す。レコードを返す宣言では、この場合も各入出力長のフィールドに初期値を入れる。 [並べ替えと 32 ビット境界の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_archive.py)

### 外部の C ヘッダーから宣言を作る

MCP の `inspect_c_header` に `{"header":"headers/lz4.h","symbols":["LZ4_decompress_safe_partial"]}` を渡すと、最大 32 関数の C 戻り値と引数型を宣言順に返す。解決できた型は `canonical` に入り、別名などで表記が異なる場合は `spelling` も返す。ヘッダーはプロジェクト内の `.h` を相対パスで指定する。ネイティブ生成と同じターゲットの Clang で単体の C17 ヘッダーとして読み込み、マクロ名、可変長引数、不完全な関数宣言を拒否する。

`apply` や `deliver` の `import_c_header` 編集では、C の引数位置を 0 始まりで指定する。次の例では、ソースのアドレスと長さを一つのバイトビューにし、C の第 4 引数をスカラー、第 2・第 5 引数を出力ビューにまとめる。

```json
{"op":"import_c_header","header":"headers/lz4.h","imports":[
  {"symbol":"LZ4_decompress_safe_partial",
   "arguments":[{"kind":"bytes","address":0,"length":2},
                {"kind":"value","parameter":3},
                {"kind":"bytes","address":1,"length":4}],
   "archive":{"dependency":21},"on_overflow":{"value":-1}}
]}
```

`arguments` 内の `value` と `bytes` の順序が SPG の引数順になる。借用ポインタは `{"kind":"resource","parameter":0,"resource":17}` で既存の `c_resource` に対応付ける。長さを C が更新する場合は `result` で論理引数とレコードのフィールドを対応付ける。Kernel は C のすべての位置を一度ずつ使い、対応する型・幅・引数順の宣言を作る。生成した宣言は元のヘッダーと同時に Clang に渡して照合する。

一回の編集は最大 32 宣言を対象にできる。既存の `c_import` を更新するには、その要素に `id` を指定する。呼び出し元が参照している ID を維持し、通常の型検査で変更後の参照を検査する。参照する資源やレコードは先に定義しておく。追加か更新のいずれかが失敗した場合はグループ全体を取り消す。MCP の `refactorings[].declared_imports` にシンボルと ID が入る。同型の引数の対応、失敗時に返す値、外部実装の振る舞いは、呼び出し側の方針と保持例で定める。 [実ライブラリでの照合](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/C_HEADER_BINDINGS.md)

同じ編集で外部関数を呼ぶ Mizume の公開関数も作るには、そのインポートに `wrapper:{"module":"decoder","name":"decode_partial","parameters":["source","wanted","output"]}` を指定する。モジュールは作業版にある名前または ID、仮引数名は `arguments` の論理順。Kernel が型付きの仮引数と転送呼び出しを生成し、公開関数の ID を `declared_imports[].wrapper` に返す。C の借用資源を使う場合は、資源の生存範囲を決めた呼び出しを別に構築する。 [公開関数の組み立てと実行](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/C_HEADER_BINDINGS.md#インポートから利用側の関数を作る)

### C ヘッダーに合う公開宣言を作る

`apply` と `deliver` の `export_c_header` は、C の公開シンボルに対応する SPG のモジュール公開関数を指定し、上流ヘッダーに合う `c_export` を作る。

```json
{"op":"export_c_header","header":"headers/crc32c.h","exports":[
  {"symbol":"crc32c_extend","function":42},
  {"symbol":"crc32c_value","function":57}
]}
```

SPG の引数順に、スカラーは C の引数一つ、バイトビューは C のポインタと直後の `size_t` の組を消費する。ポインタの読み書き区分と SPG の型を照合する。戻り値は既存の ABI が扱うスカラー。レコード結果、長さを指すポインタ、別順の引数を含む宣言には、対応を明示した構築が必要になる。

最大32宣言を一括で追加できる。`id` を指定すると、同じシンボルを持つ既存のスカラー `c_export` を同じ ID で更新する。型・名前と外部リンケージを元のヘッダーに照合し、グループ内で失敗したときは編集を適用しない。MCP の `refactorings[].declared_exports` にシンボルと ID が入る。どの SPG 関数が上流の意味を満たすかは利用側の契約と実行で確認する。 [CRC32C での照合](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/C_HEADER_BINDINGS.md#crc32c-の公開宣言を生成する)

### 公開ヘッダーから実装前の契約を作る

```json
{"op":"declare_c_contracts","header":"decode.h","module":"decoder","contracts":[
  {"symbol":"decode_counts","arguments":[
    {"kind":"bytes","address":0,"length":1},{"kind":"bytes","address":2,"length":3}
  ],"returned_lengths":[{"parameter":0,"name":"written"},{"parameter":1,"name":"consumed"}]}
]}
```

Kernel はヘッダーを読み、指定モジュールに型付きの関数と C 公開宣言を作る。引数の位置は0始まり。スカラーは `{"kind":"value","parameter":0}`、バイトビューはアドレスと長さの位置を個別に指定する。元の C 宣言で `size_t *` として読み書きする長さは、論理引数の番号を `returned_lengths` に指定する。各長さとスカラー戻り値 `returned` を含むレコードが生成される。適用前に、生成宣言を同じヘッダーと Clang で照合する。

C 側でポインタと長さが離れた順序や、値渡しの符号付き32ビットの長さも扱う。引数の対応を `c_export.layout.arguments` に保存し、ヘッダー生成・公開ラッパー・実行例が同じ対応を使う。符号付き長さを使う宣言には、負の長さを受け取った際に返す `on_negative_length` を指定する。生成するラッパーはビューや出力を使う前に検査し、負の長さがあれば指定したスカラーを返す。外部ライブラリを監査する場合、バイト列による保持例で検証する長さは実際に用意した範囲の長さ。負の入力に対する外部ライブラリの挙動は別の利用側検査が必要になる。 [実際の LZ4 公開 ABI の検査](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/LZ4_COMPATIBILITY.md#既存の公開シンボルを直接引き継ぐ)

応答の `declared_contracts` は C 公開 ID `export`、関数 ID、仮引数の ID、`result_hole`、長さに対応するフィールド ID を含む。契約用の保持例は公開 ID に結び付ける。同じヘッダーでビルドした外部ライブラリを先に検証し、実装が決まったら `result_hole` を差し替えて、同じ保持例で発行できる。 [既存の共有ライブラリの検査](AGENT_INTEGRATION.md#既存の共有ライブラリを承認済み契約で検査する)

### 旧ライブラリから保持例を準備する

CLI の `observe-library <contract.spg.json> <shared-library> <public.h> <inputs.json>` は、C 公開 ID `export` を一つと、`cases` に1〜128件の照会を受け取る。各照会は `statement` と `inputs` を持つ。書き込み可能なビューには `{"output":{"initial":[0]}}` のように初期値を渡す。入力と初期出力バイト列の合計は1 MiBまで、入出力の JSON ファイルは16 MiBまで。

既存の直接実行例から入力を選ぶ場合は、`cases` の項目を `{"from_requirement":42}` にする。明示する入力と参照は混在できる。保存例の型付き引数と、出力領域の初期バイトを使う。戻り値と書き込み結果は対象のライブラリから観測し直す。説明が必要なら `statement` を添える。参照した入力にも通常の件数・サイズの上限が適用される。

同じ入力を複数の公開入口で観測する場合は `exports:[6,12]` と `cases` を指定する。入口は重複のない1〜32件。入口とケースの組み合わせを128件までとし、入力と初期出力の1 MiBの上限も全組の合計に適用する。候補は同じリビジョンと共有ライブラリから得た各入口の結果を `exports` にまとめる。`retain_c_observations` は全組を検証し、すべての条件を一つのトランザクションで保持する。応答の `retained_c_observations.exports` に入口ごとの要求 ID を返す。

公開ヘッダーの型を照合し、共有ファイルの写しに対して、各入力を別プロセスで二度実行する。結果は候補ファイルの `cases` に、戻り値・レコード全フィールドと、書き込み可能なバッファ全体の期待バイトとして入る。実行が中断した場合や二回の結果が違う場合は診断を返す。候補とともに SPG のリビジョン・ハッシュとライブラリのハッシュを返し、保存済みの契約は変更しない。

候補を確認した後、`apply` に `{"op":"retain_c_observations","observations":"observed.json"}` を指定する。ファイルはプロジェクト直下に置く。Kernel が作業版のリビジョンと内容を照合し、入力・結果の型を検査して、対象入口にすべての例を保持条件として追加する。応答の `retained_c_observations` は対象公開 ID、記録元ライブラリのハッシュ、追加した要求 ID を含む。二度の一致は具体例の観測を示す。正当な振る舞いとして承認する範囲は要求と独立試験で確認する。 [操作の例](AGENT_INTEGRATION.md#旧ライブラリから保持例の候補を作る)

### 公開ヘッダーで配布ライブラリのリンクを確認する

```sh
mizume check-header-link public.h libexample.dylib set_option get_version
```

ヘッダーにある1〜32個の C 関数名を指定すると、Clang が直接のプロトタイプを調べ、指定した名前を参照する検査用ライブラリを実物の配布物にリンクする。 `void` を返す関数も指定できる。検査中に配布物のコードは実行しない。実装が異なる名前を公開している場合は `c_header_link_failed` を返す。 `--bundle manifest.json` で配置やファイルのハッシュも固定できる。

成功時は `linked_symbols`、最上位のヘッダーの `header_sha256`、ライブラリの `library_sha256` を返す。対象とする構成で必須のシンボルを選ぶ。リンクで判定するのは現行ターゲットでの公開名の解決。実際の引数処理や戻り値を照合する場合は `check-library` と保持例を使う。

### 配布物のファイル配置も引き継ぐ

共有ライブラリのパスの代わりに `--bundle dist/runtime.json` を `check-library` または `observe-library` に渡せる。指定ファイルは `format:1`、起点の `library`、相対パスと SHA-256 の対応表 `files` を持つ。`files` には起点も含める。相対パスはマニフェストを置いたディレクトリ内の通常ファイルを参照し、同じ配置で一時ディレクトリにコピーする。ファイル上限は256件、マニフェストの上限は256 KiB。マニフェストの順序は配置の同一性に影響しない。

macOS の `@loader_path` のようにライブラリの配置を使う場合、そのままの共有ライブラリと依存の組で検査できる。Kernel は起点と列挙した全ファイルのハッシュを実行前後に照合する。承認記録の形式4では、ライブラリ本体の `sha256` に加えて、配置とハッシュの対応を識別する `runtime_bundle_sha256` を保持する。既存の単体ファイルでは形式3を使う。外部の絶対パスやシステム依存を使う環境では、その解決条件も再現性に関わる。 [Apple の依存検索規則](https://developer.apple.com/library/archive/documentation/DeveloperTools/Conceptual/DynamicLibraries/100-Articles/DynamicLibraryDesignGuidelines.html)・[GNU リンカーの検索パス](https://sourceware.org/binutils/docs/ld/Options.html)

```sh
mizume check-library approved.spg.json --bundle dist/runtime.json public.h
mizume observe-library contract.spg.json --bundle dist/runtime.json public.h inputs.json
```

統合試験では、元のライブラリが別ディレクトリの依存を読み込む配置で3件の結果を保持した。依存だけを入れ替えると、旧ハッシュで実行前に拒否され、依存の新しいハッシュを指定しても旧結果の回帰を検出した。旧配布物が利用できない状態で、同じ公開入口の新しい実装を承認済み記録から発行した。 [配置と発行の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_library.py)

### C ヘッダーからバイト処理の公開入口を作る

`export_c_byte_pipelines` は、既存の `(状態型, byte_view) -> 状態型` の公開関数を使って、複数のバッファーを順に処理する公開入口を作る。`accumulator` はその関数の ID または公開関数の中で一意な名前。C の宣言はスカラーの初期値と、読み取り用ポインタ・直後の `size_t` の組を受け取り、同じ状態型に対応するスカラーを返す。

```json
{"op":"export_c_byte_pipelines","header":"records.h","accumulator":"crc32c_extend",
 "pipelines":[{"symbol":"crc32c_wire_record"},{"symbol":"crc32c_archive_record","views":[1]}],
 "retained":true}
```

`views` はバイトビューだけを数えた 0 始まりの位置。省略すると C 宣言の順で全ビューを使い、空配列なら初期値を返す。Kernel が各ビューを指定順に一度ずつ渡し、戻り値を次の呼び出しの状態にする。生成した関数を `accumulator` と同じモジュールに公開し、C 宣言とリンケージを元のヘッダーに照合する。最大32入口、各15ビュー。グループ内で失敗すると作業版を保持する。

`retained:true` は C 公開宣言ごとに同じ順序と委譲先を保持条件として保存する。後の検証では、同型の別のビューへの差し替えや呼び出しの省略を診断する。委譲先の計算は、公開入口の利用例や別の契約で確認する。`refactorings[].declared_exports` の各項目には C 宣言の `id`、実装の `function`、保存した場合は `requirement` が入る。 [CRC32C の公開入口](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/C_HEADER_BINDINGS.md#バイト処理の公開入口を組み立てる)

`inspect_c_header` で新規シンボルだけを照会すると、対応する公開関数の ID・名前・モジュールを `byte_pipeline.accumulators` に最大4件返す。一つに絞れる場合は、確定リビジョンを指定した `byte_pipeline.candidate_call` が同じ応答に入る。候補は型と利用できる名前で絞る。エージェントは要求に合う委譲先とビューの順を選んで送る。照会時点では編集せず、適用時にヘッダーと構造を改めて検査する。

#### 承認済みの C 入口から検証例を引き継ぐ

`export_c_byte_pipelines` に `example_source:{commit,entry}` を付けると、指定した Git コミットの同じ C 入口にある保持例から、新たな C 入口の条件を作る。各旧バイト列を入力ビューの数で等分する。第 `i` 境界は `i × バイト列の長さ ÷ ビュー数` の切り捨て。先に旧入口が元の保持例を満たすことを確認する。次に旧ライブラリの同じ実行プロセスで、指定した順に各ビューを処理し、直前の結果を次の呼び出しに渡す。各試行は別プロセスで実行する。旧版の Git ID、C 入口、元の例を条件に記録し、応答に追加した条件の ID を返す。1操作では参照観測の最大128呼び出し、元と生成した入力の合計64 KiBまでを扱う。

`inspect_c_header` に `release:{output,preserve_from}` を指定すると、互換な既存関数と保持例のある旧 C 入口を一意に選べる場合、`candidate_call` に `deliver` を返す。明示した `HEAD` はその場で完全な Git ID に解決する。旧 C 入口が複数ある場合は候補の ID を返すため、`release.example_entry` を指定できる。送信前に依頼されたビューの順序と突き合わせる。発行は候補の構造、旧版の保持条件、新しく導出した条件、成果物を同じトランザクションで検査する。導出例は旧版を使った具体的な入力の観測で、独立した利用側での試験や全入力の証明と組み合わせられる。 [CRC32C の発行試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CRC32C_BENCHMARK.md#承認した旧-c-入口から発行時の条件を作る)

#### 公開した一つの C 入口の処理範囲を改訂する

`plan_c_byte_pipeline` は、保持済みの処理順を持つ公開入口を対象に、明示したビュー順と要求文から改訂計画を作る。旧版の C 入口が、変更対象に保存されている実際の入力で元の期待値を返すことを先に確認する。同じ入力で新しい順序を観測し、結果が変わる条件だけを同じ ID で更新する。C 宣言のシンボル、ABI、ID を維持する。通常は既存の公開関数と引数の ID を使い、結果式を型付き Hole にする。

```json
{"op":"plan_c_byte_pipeline","symbol":"crc32c_archive_record","views":[1],
 "statement":"保存用の CRC は初期値とペイロードだけから計算する",
 "example_source":{"commit":"APPROVED_GIT_COMMIT","entry":42}}
```

`apply` の単一編集で計画を作る。応答の `pipeline_plan.requirement` が改訂した処理順の条件、`adjusted_examples` が期待値を変更した条件。計画を Git で承認した後、`deliver` の `preserve_from` に元の承認版、`plan_from` に計画のコミット、`revise_requirements_for` に `pipeline_plan.boundary` を指定する。編集は `implement_delegation` にその条件 ID を指定する。Kernel が Hole から実装を構築し、他の保持条件と改訂計画を検証して発行する。

別の C 入口や SPG 内の呼び出しが旧実装を使う場合は、`isolate_as:"archive_payload_only"` のように同じモジュールで使っていない関数名を指定する。Kernel は同じ型の関数と Hole を作り、指定の C 宣言だけを新しい関数へ結び直す。旧関数、既存の呼び出し、ほかの宣言と保持条件は旧実装につながったままとなる。応答には新関数の `pipeline_plan.function` と旧関数の `pipeline_plan.preserved_function` が入る。共有実装で `isolate_as` を省略すると `shared_byte_pipeline` になる。計画の承認と発行の手順は上記と同じ。 [共有する入口の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CRC32C_BENCHMARK.md#共有する公開入口の一方だけを改訂する)

### C の利用側へバイト長を返す

`c_export.result` も同じ対応表を指定できる。対象のモジュール公開関数は指定したレコードを返す。生成した入口は `size_t *` から初期長を読み、バイトビューを渡して関数を一度呼び、結果に含まれる長さを各ポインタへ書き戻して C のスカラー値を返す。指定しないバイト引数の長さは値で渡す。長さポインタは初期化済みで読み書きでき、互いに別領域で、データの範囲とも重ならないことを C の利用側が保証する。対応するフィールドや型が不正なら `invalid_c_export_result` を返す。

C の保持例ではレコードの期待値でスカラーと長さを同時に検査できる。過去の例をレビューするときは、旧宣言の各フィールドに対応する C 戻り値と長さの位置を引き継ぐ。候補がフィールドの対応を変更しても、旧例は元の C の位置で観測する。長さを値からポインタに変える変更は C 署名の差分に現れ、該当する旧例は `not_run` になる。 [同じ型の長さを取り違える回帰試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_library.py)

`{"op":"inherit_c_examples","id":50}` は、C 公開宣言 50 の実装関数を直接対象とする保持例から、入力・期待値・出力バイトの条件を引き継ぐ。依存を差し替える例は対象外。同じ入力と結果の組は一件にまとめ、`inherited_examples` に追加件数を返す。公開宣言の追加と同じ編集列に指定できる。各例は `verify:true` または `deliver` で実際の C 入口から検証する。

`from_export` に別の C 公開宣言を指定すると、トランザクション開始時の確定版から、その宣言を直接対象とする例を引き継ぐ。二つの宣言は同じ関数を指し、C の引数型・戻り型、戻り値と長さのフィールド対応が同じであることが必要。長さの対応は配列に並べた順序にかかわらず引数位置で照合する。結果の `source_export` は確定版の引き継ぎ元を示す。後続の編集で引き継いだ例の対象や結果は自動更新されない。 [zlib の公開名追加と対照](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/ZLIB_COUNTS.md#確定版の-c-入口から別名へ保持例を引き継ぐ)

## 外部アーカイブの版を固定する

共有の `native_archive` を更新する際に、既存の C 宣言を引き継げるか確かめるには `apply` または `deliver` で `update_native_archive` を使う。

```json
{"op":"update_native_archive","id":12,"header":"include/dependency.h","sha256":"0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"}
```

`id` は共有依存のノード。プロジェクト内の C ヘッダーと、新しい `sha256` またはターゲット別の `targets` を一つ指定する。Kernel はこの依存を直接参照する C インポート、資源経由のインポート、資源の取得と解放を集める。この編集時点の宣言を、ヘッダー内の型と実際に参照する C シンボルに現在のターゲットの Clang で照合し、合う場合に版の指定を更新する。`refactorings` の `native_archive` と `checked_import_symbols` で依存 ID と照合件数を返す。シンボルの欠落、型や名前の不一致では `c_header_binding_mismatch`、引数の宣言が省略されている形式では `unsupported_c_prototype` を返す。

アーカイブの `sha256` または `targets` を変更する場合、すでに外部資源の無効化を宣言した C インポートは、同じ操作の `import_invalidations:[{"import":21,"invalidates":[17]}]` で新版の契約を確認する。省略は `c_import_invalidation_unconfirmed`。同じ資源 ID を指定すれば引き継ぎ、空配列で解除し、新しい無効化も指定できる。対象はこの共有依存の C インポートに限り、重複や別の宣言は `invalid_native_archive_invalidation` で拒否する。Kernel は新しい宣言を使ってすべての資源範囲を再検査してから依存版を更新する。 [依存を変更した回帰試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_archive.py)

ヘッダーがアーカイブに対応することは依存を選定する側が確認する。ヘッダーが読み込む付随ファイルも元の相対配置で用意する。アーカイブのハッシュ、実際のリンク、保存した動作は通常の `deliver` で検査する。ターゲットが複数ある場合は各環境で照合する。 [libdeflate の版更新](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/C_HEADER_BINDINGS.md#引数付きの資源取得と依存更新を検査する)・[Zstandard の版更新](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/ZSTD_RESOURCES.md#二版の発行)

macOS または GNU/Linux で統合先を固定するには、`c_import.archive` に自己完結した `.a` の SHA-256 を小文字で指定する。MCP サーバーや CLI を起動する側の環境変数 `MIZUME_NATIVE_ARCHIVES` に、実行を許可するアーカイブを置いた絶対ディレクトリを設定する。ファイル名は `<SHA-256>.a` とする。パスやリンカーフラグを SPG の操作から渡す必要はない。

Linux ではターゲット用にビルドした ELF 静的アーカイブを使う。動的ライブラリにリンクする場合は外部依存を PIC でビルドする。生成した動的ライブラリは出力名を ELF の SONAME に使う。

macOS のユニバーサル静的アーカイブを一つのハッシュで固定できる。Kernel はファイル全体の SHA-256 を確認後、処理系のアーキテクチャに対応するアーカイブを `lipo` で取り出す。取り出したアーカイブに宣言したシンボルがあることを照合してリンクする。取り出せないアーキテクチャには `native_archive_target_unavailable`、対応部分が自己完結の静的アーカイブでなければ `invalid_native_archive` を返す。 [同じ CRC32C 依存での再ビルド](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CRC32C_BENCHMARK.md#macos-の両アーキテクチャで依存を共有する)

複数の宣言で版を共有する場合、`{"kind":"native_archive","name":"Zstandard","sha256":"…"}` にハッシュを置き、`c_import.archive` または `c_resource.archive` に `{"dependency":57}` のような参照を記録する。依存 57 の `sha256` を更新すると、参照する全宣言を候補の版に解決する。旧版のレビューでは旧宣言が指すハッシュを読み、影響の経路にアーカイブの ID を返せる。個別指定には SHA-256 の文字列を使える。

異なる OS や形式の成果物を一つの SPG で使う場合は、`native_archive` で `sha256` の代わりに `targets` を指定する。キーは `aarch64-apple-darwin`、`x86_64-apple-darwin`、`aarch64-unknown-linux-gnu`、`x86_64-unknown-linux-gnu`。値は各ターゲット用の SHA-256。現在のターゲットが未指定なら `native_archive_target_unavailable` で発行を拒否する。各環境は対応するアーカイブを独立に検証する。 [同じ SPG で異なる形式を扱う](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CRC32C_BENCHMARK.md#一つの-spg-で-linux-と-macos-の依存を指定する)

`build` の `artifact:"dylib"` と公開関数の例は、到達するインポートを対応するアーカイブにリンクする。実行ファイルでは、プログラム上のすべての外部呼び出しのアーカイブを用意する。`deliver` は候補のアーカイブをリンクして保存例を実行し、合格した成果物を確定して発行する。保存例を両版で実行するときは、その版が指定するアーカイブを使う。本体を変えずに `archive` だけを更新しても、依存する保存例は変更レビューの対象になる。署名と実装の対応、外部コードの実行に伴うホストへの影響は、アーカイブを許可する側が管理する。

アーカイブを使うネイティブリンクには、対象の標準C++ライブラリを加える。GNU/Linuxでは標準の数値関数を解決するため `libm` も加える。

simdutf の二つのリリースでは、上流を別パスでビルドしても版指定に使うハッシュが一致する準備手順を確認した。 [再ビルド手順](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SIMDUTF_OBSERVATIONS.md#同じハッシュでアーカイブを再ビルドする)

アーカイブが見つからないか指定した内容と異なる場合、宣言したシンボルがない場合は診断を返す。`artifact:"object"` は引き続き外部リンク用のオブジェクトを生成し、リンク先を選ぶ外部ビルドが依存版を管理する。 [二つの simdutf リリースの検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SIMDUTF_OBSERVATIONS.md#外部ビルドで-simdutf-を差し替える)

### 承認した静的アーカイブで CRC-32 を高速化する

実行ファイルの生成時に `MIZUME_APPROVED_CRC32_ARCHIVE` を小文字のSHA-256に設定すると、借りたバイト列をIEEE CRC-32の正準更新で畳み込む処理を照合する。状態とオクテットを直接渡す純粋な更新、論理シフトとXOR、下位8ビットの索引、表の256要素をすべて確認する。式や表が一致しない場合はSPGの更新をそのまま生成する。承認アーカイブの配置は `MIZUME_NATIVE_ARCHIVES` の規則に従う。

承認したアーカイブには、対象プラットフォームのzlib ABIを持つ `crc32_z` が必要。ホストはアーカイブのC実装が読み取り専用の借用範囲とIEEE CRCの規約を守ると確認して承認する。処理系は空の範囲を初期値として返し、非空ではzlibの前後の補数変換を適用する。選択した場合は通常の静的リンク計画でSHA-256、自己完結形式、シンボルの所在と一意性を確認する。明示した承認の形式不正、アーカイブの欠落・改変、シンボルの衝突は発行エラーになる。

`deliver` は実際にリンクした候補で保存例を検証し、受理した場合に `crc32:{archive_sha256,folds}` を成果物のSHA-256とともに返す。 `folds` は対象のSPGノードID。最適化された実行例と、同じ承認に依存するGit比較は再実行する。選択した候補には保持型の事前確認を使えない。共有ライブラリの生成には元の純粋な演算を使う。 [PNG CLI](../apps/png-chunks/README.md)

アーカイブの承認を指定していない実行ファイルでは、同じ照合に合格した更新を8バイトごとに処理する。macOS arm64はIEEEのCRC命令を、x86_64はmacOSとGNU/Linuxの双方で1バイトの更新式から導出した8枚の表を使う。GNU/Linux arm64では実行時のCPU機能に応じてCRC命令か表を選ぶ。初期値はグラフの内部状態のまま使い、空の範囲では初期値を返す。末尾は1バイトごとに更新する。外部アーカイブの追加は不要。共有ライブラリはSPGの更新を生成する。

`deliver` は `crc32_builtin` に実装名 `aarch64_ieee`、`slicing_by_8`、または `aarch64_dispatch` と、対象の `folds` を返す。`aarch64_dispatch` は一つの実行ファイルにCPU命令と表の両方が含まれることを示す。

### SHA-256の完全なブロックをarm64の命令で処理する

macOSとGNU/Linuxのarm64では、実行入口から到達するSHA-256圧縮関数を、参照先の型・関数本体・定数を含めて既知のSPG構造と照合する。表示名と割当IDを除いた構造が一致すると、パディング前の64バイト全体を処理する呼出しにCPU命令を使える。短い断片、パディング、異なる構造はSPGの計算を生成する。x86_64の実行ファイルと、x86_64およびGNU/LinuxのライブラリもSPGの計算を使う。アプリと標準モジュールは同じ構造で発行する。 [独立照合と実測](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/BINARY_LAYOUT.md#同じspgからsha-256命令を生成する)

macOS arm64のC公開成果物では、同じ照合を公開関数から到達する範囲に適用する。単体オブジェクト、静的アーカイブ、共有ライブラリに命令を生成できる。C公開例は候補成果物を使う。関数を直接観測する例、代入、内部プローブにはSPGの計算を生成する。 [C++からの照合](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/BINARY_LAYOUT.md#cから借りた入力と出力でsha-256を使う)

GNU/Linux arm64の実行ファイルでは、SHAとCRCが起動時に一度取得したCPU機能を共有し、各命令の可否を個別に判定する。機能が得られない場合はSHAのSPGの計算とCRCの表を使う。この判定を生成する実行ファイルでは `getauxval` を外部アーカイブから定義できない。 [LinuxのCPU機能](https://docs.kernel.org/arch/arm64/elf_hwcaps.html)

### 確定版の C 公開関数を静的アーカイブにする

`build` またはセッションの `compile` で `artifact:"static_archive"` と拡張子 `.a` の出力名を指定する。確定版から自己完結した C 公開関数の静的アーカイブを生成し、応答の `archive_sha256` に生成したバイト列の SHA-256 を返す。`c_header` で同じ C 公開宣言を生成できる。別の Mizume プロジェクトへ渡す場合は、ホストが `<SHA-256>.a` として配置し、利用側が上記の共有依存にその値を指定する。

```json
{"artifact":"static_archive","output":"libprovider.a"}
```

生成した位置独立オブジェクトを、GNU/Linux では GNU `ar`、macOS では Apple `libtool` の決定的な形式でまとめる。既存の出力ファイルがある場合は `output_exists` を返す。公開関数が外部インポートに到達する場合は `static_archive_requires_self_contained_library` を返す。依存のあるライブラリを組み立てる場合は、`object` の出力を利用側のビルドでリンクする。 [GNU ar の形式](https://sourceware.org/binutils/docs/binutils/ar-cmdline.html)・[Apple libtool の形式](https://github.com/apple-oss-distributions/cctools/blob/main/misc/libtool.c)

`deliver` でも `artifact:"static_archive"` を指定できる。少なくとも一つの保存済み C 公開関数の実行例が必要。Kernel は候補の `.a` の全メンバーを検証用の共有ライブラリへリンクし、その入口を実行する。合格した場合は、リンクに使った `.a` を発行し、`artifact.sha256` にそのハッシュを返す。承認済みの外部検査を設定した場合は、発行候補の `.a` が検査プログラムに渡る。 [GNU ld の全メンバー指定](https://sourceware.org/binutils/docs/ld/Options.html#index-_002d_002dwhole_002darchive)・[Apple ld のアーカイブ指定](https://github.com/apple-oss-distributions/ld64/blob/main/doc/man/man1/ld-classic.1)・[発行と C++ リンクの試験](../mizume/tests/session/native.rs)

配布する `.a` と C ヘッダーを同じ確定版から生成する場合は、`overview` に `include_snapshot_sha256:true` を指定し、得られた `revision` と `snapshot_sha256` を渡す。`deliver` を `edits:[]` で使えば、同じ指定を `build` の `artifact:"c_header"` にも渡せる。どちらかが一致しなければファイルを生成しない。発行時に編集する場合は、発行した版を同じ接続から照会する。 [確定版を指定する操作](AGENT_INTEGRATION.md#シェルから同じ構造操作を呼ぶ)

## C の資源を範囲内で使う

`c_resource` にポインタの種類 `c_tag`、ポインタを返す `acquire`、同じポインタを受け取る `release` を指定する。`c_tag` には C の構造体タグを使う。TurboJPEG の `tjhandle` のように宣言を解決すると `void *` になる場合は `"c_tag":"void"` を使う。借用には引き続き対応する資源の ID と有効なスコープが必要となる。`import_c_header` は `void *` と構造体ポインタや `const void *` を区別する。 [TurboJPEG の直接接続](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/TURBOJPEG_MODE_STATE.md#ハンドル内に移った画像ヘッダー情報)

取得の引数型は `acquire_params` に順番どおり指定する。スカラーの `i32`、`u32`、`size`、`f64` と、読み取り専用の `const_bytes`、`const_u8_bytes`、`const_char_bytes` を使える。バイト引数は `byte_view` を受け取り、C のポインタと直後の `size_t` に展開する。空のビューではヌルポインタもあり得る。C アダプターは取得呼び出しが戻る前にバイト列の使用を終える。取得後にも必要な場合は外部側で内容をコピーする。

`acquire_params` の省略時は引数を取らない。`release_returns` は `i32`、`u32`、`size` のいずれかで、省略時は `void`。資源の `archive` は取得・解放・借用呼び出しに共通の版を指定する。

`{"kind":"with_c_resource","resource":17,"args":[27],"body":31,"on_unavailable":34}` は式 27 を外側の範囲で評価し、取得を一度呼ぶ。`args` の個数と型は宣言に合わせ、取得に引数がなければ省略できる。複数の式は指定順に一度ずつ評価する。非ヌルならブロック 31 を実行してから同じハンドルの解放を一度呼び、ヌルならブロック 34 を実行する。ブロックを入れ子にすると、通常の実行では内側から順に解放する。取得失敗後の戻り値や別の処理は、呼び出す側がブロック 34 で決める。

取得に別の C ハンドルが必要なら、子の `c_resource.acquire_borrow` に `{"resource":17,"argument":1}` のように親資源の宣言 ID と挿入位置を指定する。位置はバイト引数を展開する前の `acquire_params` の要素の直前、または末尾を 0 始まりで数え、省略すると先頭に挿入する。子の `with_c_resource.acquire_scope` には有効な親の `with_c_resource` の ID を指定し、`args` には `acquire_params` の引数を渡す。Kernel は宣言とスコープの一致を検査し、同じ引数順で LLVM の呼び出しと C のヘッダーを生成する。親の取得が失敗した範囲、別の関数、子自身のスコープからの借用は `invalid_c_resource_scope`。無効な親資源の宣言と挿入位置は `invalid_c_acquire_borrow`。

子の取得・利用・解放は親が有効な範囲で行われる。外部 C が子を通じて親を参照する場合は、子の解放処理や代替の解放処理の終了までに、子から親への依存が解消されることを利用側の契約で確認する。 [SQLite の接続と文の検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SQLITE_PREPARE_SCOPE.md#接続の範囲内で文を取得して解放する)

`with_c_resource.release_result` に既にスコープ内にある可変の局所変数の ID を指定すると、正常に本体を出たあと、解放呼び出しの戻り値をその変数へ代入する。変数の型は `release_returns` の SPG 型に一致させる。`u32` は `i32` に同じビット列で渡す。取得が失敗した場合は `on_unavailable` が実行され、自動代入は行われない。`c_resource.require_release_result:true` を指定すると、その資源を使うブロックで受け取り先の省略を `missing_c_release_result` で拒否する。`void` の解放や型・有効範囲が合わない受け取り先は `invalid_c_release_result`。省略が許される資源では、指定がなければ解放時の結果を破棄する。戻り値の意味や失敗後の対処は利用側の契約に従う。 [SQLite の解放結果](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/C_HEADER_BINDINGS.md#解放で初めて分かる-sqlite-の失敗を伝える)

解放の戻り値によって所有権が残る C API には、`c_resource.release_retry` に `{"retained_result":5,"fallback":"sqlite3_close_v2","fallback_returns":"i32"}` のような契約を指定できる。`retained_result` の型は `release_returns` に合わせる。指定した結果のときだけハンドルが有効なまま残り、他の結果では解放が所有権を消費することを宣言する。`fallback` は残ったハンドルを一度受け取って所有権を引き取る C 関数。戻り値は `fallback_returns` に宣言し、省略時は `void`。取得・解放と同じ依存アーカイブに含め、ヘッダーの照合対象にする。

最初の解放で所有権が残ったとき、`with_c_resource.on_release_retained` があれば、そのブロックでも同じハンドルを借用できる。ブロックから戻ると同じ解放を一度だけ再試行する。再試行で所有権が残った場合、または回復ブロックを省略した場合は、代替の解放に引き継ぐ。`release_result` は回復ブロックに入る前に最初の結果を受け取り、再試行後には再試行の結果を保持する。代替の解放の結果は破棄し、最後の解放試行の結果が残る。C API の所有権の規則はヘッダーからは決定できないため、依存を選定した側が契約を確認する。 [再試行と遅延解放の実測](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/C_HEADER_BINDINGS.md#接続が残る-sqlite-の-close-を再試行する)

ハンドルを使う C 呼び出しは、`c_import.borrow:{"resource":17,"argument":0}` で、対象資源とポインタの挿入位置を指定する。位置は `signature.params` の各論理引数の直前、または末尾を 0 始まりで数える。バイト引数はポインタ・長さに展開する前の一引数。明示した引数順を使う場合は `borrow.argument` を省略し、その引数順で `resource` を一回指定する。スコープ内の `unsafe_c_call.scope` に対応する `with_c_resource` の ID を指定する。SPG の引数配列には既存の型付き引数だけを渡す。取得に失敗した側や別の関数、範囲の外で使うと `invalid_c_resource_scope`。借用する宣言が独自のアーカイブを指定した場合や、無効な位置・資源を指定した場合は `invalid_c_resource_borrow`。

一つの C 呼び出しが同じ種類の資源をまとめて無効にする場合は、`c_import.invalidates:[17]` に対象の資源宣言 ID を指定する。宣言済みの `c_resource` を重複なく指定する。Kernel は直接の呼び出しと Mizume の関数を経由する呼び出しを検査し、一致する資源のスコープが開いていれば `active_c_resource_invalidated` で拒否する。診断の `resource_invalidation` は資源宣言 `resource`、開いているスコープ `scope`、無効化する外部呼び出し `operation` を指す。条件付きの呼び出しも可能性として検査し、取得に失敗した側には取得に失敗した資源のスコープを作らない。

`import_c_header` で同じ ID・C シンボル・依存の宣言を取り込み直すとき、`invalidates` の省略は従来の宣言を引き継ぐ。無効化を宣言済みのインポートでシンボルまたは依存を変える場合は、`invalidates` を明示する。明示の配列で変更でき、空配列は宣言を取り除く。汎用の `replace` で無効化を宣言済みのインポートの対象・宣言内容を変更した場合や、そのインポートが使う共有アーカイブの版を変えた場合も `c_import_invalidation_unconfirmed` になる。借用資源の依存先自体を入れ替える場合は、同じトランザクション内で該当のインポートを取り込み直し、古い宣言を明示的に解除してから再指定する。C の関数型からこの規則を推定できないため、依存を選定した側が公開仕様などを参照して指定する。検査できるのは、Mizume の呼び出し関係と宣言から分かる境界。並行スレッドの処理や未宣言の外部コールバックは範囲外となる。

C の実装が同期呼び出し中だけ資源を借り、所有権を取ったり解放したりしないことは、外部ライブラリの契約に基づく。Mizume は通常のブロック終了で解放を生成する。異常終了や強制停止での後始末、外部ライブラリが所有権を引き取ったあとの処理は外部契約の範囲となる。 [順序・失敗・静的診断の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_archive.py)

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

保持条件は、追加された対象呼び出しと共有中継への経路も検査する。現行の検査は、選んだ仮引数を直接読む引数と、範囲外から中継へ渡す指定リテラルを扱う。予期しない値や、未指定の公開境界が途中に現れた場合は `parameter_flow_violation` を返す。承認済みの発行では、新版が条件自体を削除していても旧条件を照合する。

後続の編集で従来値を渡す呼び出しや新しい非公開の中継を追加する場合、同じバッチに `{"op":"enforce_parameter_flow","requirement":312}` を追加できる。確定版と同じ保持条件の下で、既に受け取っている値を特定し、新しく必要になった経路には仮引数と呼び出し側の引数を追加する。対象への引数は、保持した従来値と一致する場合だけ置き換える。既存中継で値の出所が判定できない場合、別の値・式や未指定の公開境界がある場合は診断を返す。

## C 公開関数の固定引数付き入口

`bind_c_argument` は公開中の C シンボルを指定し、その引数を一つ固定した委譲関数を同じモジュールに追加する。引数の位置は C シグネチャの 0 起点で、ポインタと長さを束ねる `const_bytes` は 1 項目と数える。固定できる型は `i32` と `u32`。符号なし上位ビットを使う値は、同じ 32 ビット列を持つ符号付き整数で渡す。

```json
{"op":"bind_c_argument","symbol":"XXH32","variant":"XXH32_unseeded","argument":1,"value":0}
```

`inherit_examples:true` を加えると、固定する位置に同じ値を渡す保持例を旧 C 公開宣言とその実装関数から選ぶ。その引数だけを除き、残りの入力と期待値を新しい C 公開宣言の条件として保存する。実行時だけ依存を差し替える例は引き継がない。同じ入力と期待値の組は一件にまとめ、`inherited_examples` に件数を返す。`verify:true` または `deliver` を使うと、新しい C の入口でこれらの条件を実行する。

`retain_delegation` に要求の文面を渡すと、新しい C 公開宣言を対象に、委譲先、固定する位置と値、残りの引数の順序を保存する。保持した条件の ID は `delegation_requirement` に入る。同じ C シグネチャのまま別の実装を公開した場合も、Kernel は新しい結び付けで条件を検査する。条件は `{"function":ID,"argument":位置,"value":固定値}` として保存できる。

元の C 宣言と関数を保持し、固定した項目以外の仮引数と ABI を宣言順で引き継ぐ。名前の衝突、位置や型の不一致は編集前の作業版を保持して拒否する。戻り値の `id` は新しい C 公開宣言の ID。MCP の `apply` では該当する `inserted` 項目に入る。既存の保存例を同時に検証するには `verify:true` を使う。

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

新規構築で1バイト更新をすでに選んだ場合は、`implement_byte_fold {function,update}` を使う。対象は `(State, byte_view) -> State` の空の本体と戻り値の Hole。更新は `(State, i32) -> State` の完成済みで作用を持たない関数を指定する。Kernel がバイト順の走査を作り、`implemented_byte_fold.call` に更新の呼び出し ID を返す。既存の版がなくても使え、保存済みの結果例は `verify:true` または発行時に照合する。

同じ署名と直接の保持条件を持つ空関数では、戻り値を Hole にして `complete_call {function,library,byte_fold:true}` を送る。Kernel が初期状態、添字、ループ、バイトの読み取り、選択した更新への呼び出しを組み立てる。呼び出し ID に加え、埋めた戻り値の ID を `completed_call.hole` に返す。候補が一意に決まらない場合は空関数を維持する。 [CRC32C の生成](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SCALAR_COMPATIBILITY.md#空の関数に走査を組み立てる)

### 保存例から条件分岐を組み立てる

`{"op":"complete_dispatch","function":52,"library":14,"flag":51}` は、空の公開関数 52 の `bool` 仮引数 51 の値に応じて、ライブラリの純粋な公開関数へ委譲する。残りの仮引数を同じ順で受け取り、同じスカラー型を返す関数が最大 8 件まで候補になる。両方の `bool` 値について、対象関数を直接呼ぶ保持例を合計 2〜64 件指定する。

Kernel は保持例の入力からフラグを除いて候補をネイティブ実行し、真と偽でそれぞれ一つに絞る。候補の組み合わせを一つずつ実行せず、同じ候補関数の同じ引数は結果を共有する。採用した呼び出しと分岐を構造として生成し、たどり着く場合にだけその呼び出しを実行する。元の関数、仮引数、Hole の ID を維持し、全保存例に合格したとき `completed_dispatch` と検証した件数または ID を返す。MCP では単独の編集として使う。

`retain_delegation` に要求文を指定すると、フラグと両方の委譲先を保持契約として保存し、`completed_dispatch.delegation_requirement` に ID を返す。後の変更では、指定したフラグで分岐し、残りの引数を順に渡して、その枝の指定先を一度呼んだ結果を返すことを静的に検査する。委譲先を事前に指定する場合は、対象の Hole と `delegation:{"flag":51,"when_false":40,"when_true":41}` を保存し、`implement_delegation` を使う。

候補が複数残った値について、反対のフラグ値の保存入力で候補が異なる場合は、`ambiguous_dispatch` に `from_requirement`、`flag_position`、設定する `flag_value`、候補の戻り値を提示する。その入力に望む結果は要求者が決め、`derive_example` で保存できる。候補の中に検査し切れないものがある場合は `dispatch_inconclusive` を返して確定を見送る。 [XXH32 の再現](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/API_MIGRATION.md#保存例から二つの分岐を完成させる)

## 浮動小数点の値と保存例を指定する

リテラルの編集には `{"kind":"f64","value":{"decimal":"0.1"}}` を使える。正確なビット列を指定する場合は `{"kind":"f64","value":{"bits":"4591870180066957722"}}` と書く。有限値は十進表記から丸めて入力でき、NaN と無限大は `bits` で指定する。ツール応答とSPGは `bits` を返す。幅の大きなビット列は十進文字列で渡す。

関数例の引数 `inputs` と期待値 `expected_result` には `{"f64":{"decimal":"0.1"}}` または `{"f64":{"bits":"4591870180066957722"}}` を使う。保存と実行結果の照合では正負のゼロも区別する。C 宣言の `f64` は `double` になる。 [数値の意味論](DESIGN.md#倍精度浮動小数点)

## 公開関数の戻り値を保存する

`{"kind":"requirement","statement":"最大値の次は最小値に折り返す","targets":[17],"inputs":[2147483647,1],"expected_result":-2147483648}` は、指定した引数で公開関数 17 を呼んだ結果を検査する。関数を直接呼ぶ例では、モジュール公開関数を一つ対象にする。入力は `i32`、`bool`、`byte_view`（0～255 の整数配列、各 8 MiB まで）、`size`（例 `{"size":4}`）を受け付ける。[`f64` の入力と期待値](#浮動小数点の値と保存例を指定する)も指定できる。入力と期待値の `size` には同じ `{"size":値}` を使う。`値` は符号なし整数または十進文字列。保存する SPG とツール応答は、`2^53−1` を超える値に十進文字列を使う。既存の SPG と JSON Lines セッションは従来の整数表現も読み取れる。たとえば `{"size":"18446744073709551615"}` は 64 ビットの最大値を表す。終了コードやファイル条件は別の要求で指定する。確定時には署名と引数・期待値の型を検査する。戻り値の照合は `verify` または `apply` の `verify:true` で実行する。SPG に CLI 入口や C 公開宣言を追加する必要はない。

レコードを返す関数では `expected_result: {"record":10,"fields":{"11":0,"12":{"size":4}}}` のように、照合するフィールド ID をキーにする。その関数が返すレコード型と、各フィールドの所属・型を確定時に検査する。実測値の `fields` には指定したフィールドの値が入る。フィールドを追加した場合も既存の条件をそのまま検査できる。旧版レビューで指定されたフィールドを候補に適用できない場合は `not_run` を返す。

レコード型のフィールドには、たとえば `{"record":20,"fields":{"21":{"record":10,"fields":{"12":{"size":4}}}}}` と同じ形式を入れ子にして使う。戻り値の条件は各階層で観測するフィールドを選べる。レコードを受け取る公開関数の `inputs` にも同じ形式を使い、各階層で全フィールドに同じ型の値を指定する。フィールド ID と宣言順からネイティブの引数を作る。非公開レコードの内部はこの形式で指定できない。レコード型を変更して旧入力を再利用できない場合、候補上での結果は `not_run` と `incompatible_example` になる。 [入力の検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_records.py)

`targets` に `c_export` の ID を一つ指定すると、別にビルドした動的ライブラリをロードし、その公開シンボルを C ABI で呼び出す。結果に `function` と `c_export` の両方の ID を返す。`u32` の入力・期待値は同じ 32 ビットの `i32` として表す。バイトビューは C 側でポインタと長さに展開する。C 例では `substitute` を使えない。過去の C 例をレビューするときは公開名と C 署名で対応付け、同じ名前の宣言が差し替えられても旧条件を照合する。公開名の消失や署名違い、承認済みの引数配置や負の長さへの応答の変更は、その旧例の `not_run` と旧 C 宣言の差分の両方に現れる。 [動的ライブラリのシンボル探索](https://developer.apple.com/library/archive/documentation/System/Conceptual/ManPages_iPhoneOS/man3/dlopen.3.html)・[C 例の回帰試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_library.py)

Kernel は対象と到達先を一時試験バイナリにコンパイルする。到達する Hole やファイル・配列操作は生成前に診断する。対象・入力の重複はまとめる。外部 C に依存する直接例は対象関数ごとに分け、リンクするシンボルを指定して、特定の入力で呼び出しが最適化されても同じ初期化処理が走るようにする。C 公開シンボルの例は、生成した動的ライブラリ全体をロードする。外部 C を取り込む SPG では、C 公開シンボルの例と直接例に別の試験バイナリを使う。外部 C の実装を含む組では、入力ごとに別プロセスと一時作業ディレクトリで試す。同じ依存差し替え条件の組を一つのプロセスで試せる場合も、指定された期限までに完了しないか異常終了した場合は各入力を別プロセスで再実行する。 [外部初期化を分離する試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_archive.py)

戻り値の全ビットを取得し、要求ごとに `function_checks` へ対象 ID、期待値、実測値、プロセス終了状態、合否を返す。期限切れや異常終了では実測値は `null`。検証付き編集の失敗では `function_example_failed` 診断の `function_result` に結果を含め、確定版を保持する。有限個の入力での観測なので、すべての呼び出しの経路・互換性を確かめるには別途、構造契約や独立した利用側試験を使う。

`inputs` と `expected_result` に列挙値を指定するときは `{"choice":型ID,"variant":種類ID}` を使う。公開レコードのフィールド値でも同じ形を使える。

### 戻り値と出力バッファを同時に検査する

引数の型が `byte_output` なら、関数例の該当位置に `{"output":{"initial":[0,0],"expected":[65,0]}}` を指定する。`initial` の長さを容量として渡す。`expected` を指定すると同じ長さの全バイトを照合する。作業領域として渡す場合や戻り値だけが契約に含まれる場合は `expected` を省略できる。配列はそれぞれ 8 MiB まで。試験バイナリは各出力引数に独立した領域を用意し、一回の呼び出しに対して戻り値と指定された出力を検査する。出力領域を共有する C 利用側の確認には、実際に同じポインタを渡す外部試験を使う。

`function_checks.outputs` は照合した引数について位置 `argument`、容量 `bytes`、不一致があれば `first_difference` に最初の位置・期待バイト・実測バイトを返す。スカラーまたはレコードの観測値が一致しても、出力に不一致があれば `verify:true` での確定は失敗する。旧版の例を `review` で照合する場合も同じ出力条件を使う。`nodes` の `file_sizes_only:true` は `output_bytes` に容量を表示し、照合条件がない場合は `output_checked:false` も返す。 [C の書き込み境界と検証](DESIGN.md)

同じ関数または C 公開境界に同じ引数と出力の初期バイトを渡す条件は、一回の呼び出し結果を共有する。同じ引数に複数の出力条件があれば、それぞれをその結果と照合する。呼び出しごとに外部の状態が変わる場合も、相反する出力条件が別々の観測によって同時に合格することを防ぐ。 [同じ呼び出しを照合する試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_archive.py)

### 保持容量を指定してファイルを畳み込む

```json
{"kind":"fold_file","path":14,"initial":21,"state":22,"byte":23,"update":26,"max_buffer_bytes":32768}
```

`initial` と `update` は `state` と同じ型。状態は `i32`、`bool`、`size`、列挙型、またはレコード。`state` と `byte`（`i32`）は更新式専用なので、それぞれ新しい `parameter` ノードを割り当てる。ファイルが空なら初期値を返す。Kernel は更新式と呼び出し先の構造を検査し、読み込み中に外部作用を起こし得る操作や、任意の条件の反復や再帰を拒否する。反復を使う場合は `for_range` で範囲を指定する。任意の `status` は畳み込みの外側にある可変 `i32` 局所変数の ID。指定すると読み取り失敗をプログラム側で処理できる。任意の `until` に、各更新後の `state` を参照する `bool` 式の ID を指定すると、最初の真でその状態を返す。

`max_buffer_bytes` は入力を区間に分けるときの確保上限。読み込めるファイルサイズは[実行入口の読み取り上限](#読み取り上限を実行入口で指定する)で決まり、明示的に指定すると8 MiBを超えるファイルも処理できる。ファイルの読み取りと分類し、許可されたパスに関する条件を適用する。有効な対象は実行ファイル。 [処理系の意味とエラーの境界](DESIGN.md#容量を指定したファイルの畳み込み)

`stdin_max_bytes` を指定した畳み込みは、`path` の値が一文字の `-` のときに標準入力を読み取る。上限はこの畳み込みで標準入力から受理するバイト数。上限までに受け取ったバイトを先に処理し、停止条件が成立すればその結果を返す。処理を続ける場合は、EOF と上限超過を区別するために一バイト確認する。ファイル名の `./-` は通常のパスとして扱う。ファイルの読み取りにはこれまでどおりパス由来の予算を用いる。作用照会では、標準入力を使う可能性を `stream_read` に含める。

結合した状態を1バイトずつ更新する関数がすでにある場合は、`implement_file_fold {function,update,initial,max_buffer_bytes}` を使う。対象は `path` 一つから値の状態を返す空関数と戻り値の Hole。更新は、状態と `i32` のバイトを引数に取り、同じ型の状態を返す。初期値は状態の型に合わせる。`{"function":42}` を指定すると、同じ型を返す引数なしの純粋な関数を呼ぶ。別の走査でも同じ初期化関数を使える。値を直接指定するレコードなら `{"record":12,"fields":{"10":0,"11":false}}` のように、すべてのフィールドを指定する。Kernel が一回の読み取りと更新呼び出しを組み立て、`implemented_file_fold.fold` に埋めたノード ID を返す。`verify:true` または発行時に、保存した実行条件を別途照合する。

実行条件の `streams` で `stdin` を指定すると、`stdout`、`stderr`、終了値を同じ呼び出しで照合できる。標準入力はテキスト、バイト列、繰り返しバイトで指定し、各8 MiBまで。引数と初期ファイルが同じでも標準入力の値が異なる条件は別々に実行する。`runs[].stdin_bytes` と `nodes.file_sizes_only` の `stream_sizes.stdin` には大きさを返す。 [保存条件の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/files/test_standard_input.py)

### 固定幅のブロックを借りる

`fold_file` の `byte` または `line` に代えて、`"block":{"binding":24,"width":50,"prefix_bytes":84}` を指定できる。指定した `binding` に読み取り専用の `byte_view` として渡す。最初の一回だけ `prefix_bytes` の幅を使い、省略時は最初から `width` を使う。それぞれ1〜8,388,608バイト。全ブロックは同じ入力から順に読み、通常ファイルと標準入力で同じ範囲に区切る。

入力窓より大きいブロックは、複数の窓から組み立てる。`max_buffer_bytes` は読み取り窓の上限。窓と別に、指定したブロックまたは前置きの最大幅を収める領域を使う。正常なEOFで幅より短い末尾があれば一度だけ渡す。空の入力は初期状態を返す。読み取りの失敗や上限超過では短い末尾を渡さず、従来の `status` を適用する。 読み取り予算には、早期終了までに窓へ読み込んだバイトを含む。`until` が真になればその更新済み状態を返す。ブロックは更新式だけで参照できる。 [バイナリSTLの検査](../apps/stl-check/README.md)

#### 状態に応じて次の長さを指定する

固定の `width` と `prefix_bytes` に代えて、`"block":{"binding":24,"request":{"bytes":42,"fragment_bytes":8192,"complete":43}}` を使える。 `bytes` は畳み込み状態だけから1〜4,294,967,295の `size` を返す純粋な式。次のデータが到着したときに、その領域について一度だけ評価する。空入力や直前の領域の直後に終わる入力では、新しい要求を評価しない。無効な値は状態コード65になる。

指定領域を `fragment_bytes` ずつ借り、最後の断片を渡すときだけ `complete` を真にする。領域の指定長が断片幅以下なら、一度の更新で完全な範囲を借りられる。途中の正常なEOFで残った非空断片は一度だけ渡し、 `complete` は偽。断片幅は1〜8,388,608バイトで、要求した領域の長さによらず、読取り窓に加えて保持する量は断片幅まで。物理的な読み取り窓やパイプの書き込み分割が変わっても、同じ入力と状態では同じ論理断片を渡す。

`complete` は更新式だけで参照できる。 `until` は各更新後の状態を評価し、読み取り窓へ実際に先読みしたバイトを予算に含める。状態で長さを指定する場合も、名前付きファイルへの `output.copy_input` を使える。 [PCM WAVEでの利用](../apps/wav-layout/README.md)

エージェントは `mizume call PROJECT describe '{"kind":"fold_file"}'` で、このノードの型定義だけを取得できる。

#### 検査したバイトをそのまま保存する

`block` では `"output":{"path":40,"max_bytes":1073741824,"copy_input":true,"accept":42}` を使える。同じ読み取りで状態を更新し、その入力バイトをそのまま宛先と同じディレクトリの一時ファイルに書く。上限にはヘッダーと短い末尾を含む出力全体を算入する。出力は名前付きファイル。入力はそのままコピーし、標準出力や行選択との併用は拒否する。

`copy_prefix` と `copy_suffix` には、操作の外側にある初期化済みの `byte_buffer` をそれぞれ指定できる。指定したバッファを一時ファイルの先頭と末尾に書く。両方の長さを先に出力予算から差し引き、残りを入力のコピーに使う。後置バッファはEOFと受け入れ条件の確認後に書く。バッファへの参照を保持するのは、この操作の実行中だけ。 [WAVEヘッダーとパディングの生成](../apps/wav-wrap/README.md)

`reject_when` があれば各更新後に評価する。最後の `accept` は、短い末尾を含めてEOFまで読み取った後の状態を評価する。途中の読み取り・書き込み・容量の失敗、または判定で拒否した場合は一時出力を破棄する。許可する読み取り先と書き込み先はそれぞれ型と作用で照合される。明示的な拒否の状態を診断に使うには、行選択と同じ `status`・`rejected_state` を指定する。 `until` は併用できない。 [検査済みSTLの保存](../apps/stl-export/README.md)

#### EOFで先頭と末尾を確定する

先頭バッファを確保したブロックコピーでは、`output.prefix_patch` に位置、整数形式、最終状態から得る値を指定できる。

```json
"prefix_patch":[{"offset":4,"format":"u32_le","value":51},
                {"offset":64,"format":"u32_le","value":53,"when":52}]
```

位置は先頭バッファ内の0始まりのバイト位置。形式は `view_word` と同じ2・4バイトとバイト順、値は符号なしの `size`。指定範囲は互いに重ならず、バイトバッファ上限に収まることを型検査時に確認する。実際の長さと整数幅は実行時に確認する。`when` が偽の項目は読み書きも値の評価も行わない。 `suffix_patch` は同じ指定を `copy_suffix` の先頭からの位置に適用する。固定末尾の書き込み前に値を更新するため、先頭を更新しなければシークは発生しない。

`on_end` には末尾に追加するバイトと任意の条件を指定する。これらの式を評価するのは、入力を正常に閉じて `accept` を通過した後。式が参照できる入力は最終状態で、直前のブロックの借用は終了している。固定の `copy_suffix` の後ろに実際に選ばれた末尾バイトを追加し、出力予算に算入する。先頭の値が変わった場合は一時ファイルに書き戻す。入力の先頭・末尾バッファを変更しない。範囲外の値、上限超過、書き込みやシークの失敗では、既存の宛先をそのままにする。 [長さが未定のPCMを包む](../apps/wav-wrap/README.md)

### 一行ずつ借りる

`byte` による一バイトの束縛に代えて、`"line":{"binding":24,"max_bytes":1048576}` を指定できる。`binding` は `byte_view` の仮引数。更新式は行を読み取りながら有限の範囲を反復できる。行末のLFを除いた長さを `max_bytes` と照合する。行の畳み込みは、`output.keep_line` を指定すると別のファイルへ書き出せる。 [行の境界と寿命](DESIGN.md#一行ずつ借りる読み取り)

行の処理に外側の値を渡すには、`line` に `"captures":[{"binding":27,"from":12}]` を追加する。27は処理内の仮引数、12は外側のスコープにある同じ型の束縛。対応する型はスカラー、レコード、読み取り専用の `byte_view`。指定した仮引数は更新式、終了条件、行を選ぶ条件、出力を受け入れる条件で読み取れる。

行設定に `"ordinal":33` を追加すると、更新と出力の行選択に1始まりの行番号を `size` の仮引数33として渡す。番号は読み取った行で進み、選別で出力しなかった行にも割り当てる。カスタム境界がある場合は、物理的なLFの数ではなく区切られた論理レコードを数える。

行設定に `"previous":{"binding":31,"present":32}` を追加すると、その回の更新と出力の行選択から、直前の行を31の `byte_view` として借りられる。32の `bool` は直前の行の有無。最初の行では空のビューと偽を渡す。空行の有無は印で区別できる。最終状態だけを扱う式には両方の束縛を渡さない。 [連続する同じ行の除去](../apps/line-uniq/README.md)

### 行のキーを所有する索引を構築する

```json
{"kind":"with_line_index","binding":20,"build":21,"body":22,"on_failure":23}
```

`binding` は `{"kind":"line_index_binding","name":"trips"}` のノード。 `build` は可変 `i32` の `status` を持つ `fold_file` で、`line.collect_index` に次の設定を置く。

```json
{"key":24,"flag":25,"when":26,"reject_when":27,"accept":28,
 "rejected_state":29,"max_entries":262144,"max_key_bytes":8388608}
```

`key` は現在行から借りた `byte_view`、`flag` はそのキーに対応する `bool` の式。状態を更新した後に任意の `reject_when` を評価し、真なら入力を拒否する。任意の `when` が偽なら、その行のキーは追加しない。両方を省略した場合は各行を追加する。キーにはバイト列の完全一致を使い、件数は1〜262,144、キー本体の合計は1〜8,388,608バイトの範囲で上限を設定する。

読取りとクローズに成功した後、任意の `accept` を更新済みの所有状態と通常の捕捉値で評価する。ここまで成功したらキーを一度整列して重複を調べ、確定した索引を `body` 内に束縛する。ほかの出力の設定や `until` はこの構築foldと併用できない。構築に失敗すると `on_failure` を実行し、その時点の `status` を読める。行・EOFの拒否と容量超過は65、確保失敗は66、重複は67、入出力の失敗は74。読み取り中またはEOF条件の失敗は重複検査より先になる。別の可変束縛を `rejected_state` として指定すると、行の拒否とEOF条件の失敗の時点の状態を参照できる。

`{"kind":"line_index_flag","index":20,"key":30}` は `i32` を返す。キーが未登録なら −1、登録済みの値が偽なら0、真なら1。構築後の処理に追加の行foldがあれば、`line.index_capture` に `{"binding":31,"from":20}` を指定し、そのfoldの式から索引を借りる。31にも `line_index_binding` を宣言する。索引を束縛の外へ返したり、所有状態に保持したりする操作はない。 [利用例と診断](../apps/gtfs-route-count/README.md)

別の行で使うバイト列の値を所有するには、`flag` の代わりに `"payload":{"value":32,"max_bytes":4194304}` を指定する。32はキーと同じ現在行から借りた `byte_view`。登録する値の合計は1〜8,388,608バイトの範囲から指定した上限を守り、空値も登録できる。真偽値とバイト列は索引ごとに選び、種類の異なる検索を拒否する。

```json
{"index_capture":{"binding":31,"from":20,"probe":{"key":33,"present":34,"value":35}}}
```

バイト列の検索では、行の投影を計算した後に33のキーを評価し、34に登録の有無を示す `bool`、35に借りた `byte_view` を束縛する。未登録時は偽と空のビュー。登録済みの値が空の場合は真と空のビュー。両束縛を行の更新と出力の選択・内容に利用でき、同じ検索結果を共有する。最終条件や `until` は行の束縛を受け取らない。 `output.line_parts` ではビューを出力領域にコピーするので、索引のアドレスや所有権は出力に含まれない。 [バイト列を借りてCSVに付ける例](../apps/gtfs-stop-names/README.md)

### 二つのファイルの行を借りる

```json
{"kind":"fold_line_pair",
 "left":{"path":14,"binding":21,"present":22,"terminated":23},
 "right":{"path":15,"binding":24,"present":25,"terminated":26,"advance":30},
 "initial":16,"state":27,"update":28,"status":19,
 "max_buffer_bytes":32768,"max_line_bytes":1048576}
```

左右の `path` と `initial` を評価し、LFで区切った二行を同時に借りる。各入力の `binding` は `byte_view`、`present` と任意の `terminated` は `bool` の仮引数。存在する行の `binding` はLFを除いた範囲を持つ。EOF の入力は空のビューと偽の印を渡すので、`present` で実際の空行と区別できる。両方がEOFなら、その時点の状態を返す。

`update` は前の `state` と左右の行・印を使い、同じ型の状態を返す。各入力の任意の `advance` は更新後の状態と、その時点の左右の行・印を使う真偽値の式。省略時は常に真。真で行が存在する側だけを読み進める。少なくとも一方を進められないと終了値65で失敗する。更新と読み進めの関数は借りた行の範囲と値を使う純粋な計算に限る。

出力を伴わないときは `until` に、更新済みの `state` だけを参照する純粋な `bool` 式を指定できる。真の更新では `advance` を評価せず、二つの読取りを閉じてその状態を返す。初期値や両入力の EOF では条件を評価しない。`output` との併用は拒否する。

`max_buffer_bytes` と `max_line_bytes` は入力ごとに適用する。両方のパスに対して読み取りの許可と予算を検査する。`status` があれば、失敗時は初期状態を返して可変 `i32` に終了値を格納する。省略時は失敗した時点でプロセスを終了する。 [資源と状態](DESIGN.md#二つの入力の独立した進行)・[実行例](../apps/line-compare/README.md)

入力ごとの `stdin_max_bytes` で、パスに `-` が来た場合は指定の上限で標準入力を読む。標準入力とファイルはそれぞれの予算を守る。両入力で同時に標準入力を選ぶと、読み取る前に入出力エラー74を返す。`./-` は通常ファイルを指す。作用照会に `stream_read` が加わる。

左右の入力には任意で `"previous":{"binding":31,"present":32}` を追加できる。その側を読み進めた回に、直前に消費した行を32の印とともに31の `byte_view` に借りる。最初の行を読む回や、その側を進めなかった回は印が偽でビューは空。EOF に進んだ回も直前の行があれば借りられる。`update`・`advance`・出力の選択と拒否から参照できる。投入順を検査するときは、今の `present` と直前の `present` が両方真になる回を調べる。 [整列済み入力の併合](../apps/merge-lines/README.md)

`previous` を指定した側には、`"projection":{"binding":34,"value":35,"absent":36,"previous":37}` も追加できる。34と任意の37は、同じ `borrowed_record` 型の読み取り専用仮引数。35はその側の行、その行の印と更新前の `state` を使う純粋な式で、新しい行がある回に一度評価する。行を留めた回は保持した結果を渡す。36は同じ行の仮引数だけを参照できる純粋な式で、読み取りの開始前に空ビューを渡して一度評価する。現在行または直前行の印が偽なら対応する束縛にこの値を使う。37に直前の解析結果を渡すのは、その側に直前の行がある回だけ。各式の借用元は同じ側の行に限定する。両束縛は更新・進行・出力の式から利用でき、最終条件・所有状態へ持ち出すことはできない。 [停車時刻での利用と測定](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/ROW_BOUND_COLUMNS.md#二つの入力の停車時刻を比較する)

`output` を加えると、`path` に指定した出力へ、`keep_left` か `keep_right` が真の行を書き出す。どちらかの選択式を指定し、省略した側は選ばない。選択式は更新後の状態と左右の行・印を使う。存在して今回読み進める行だけを書き出せる。両方を選んだときは左、右の順で、各行のバイトと末尾のLFを保つ。`output.ensure_lf:true` では、選んだ行の末尾にLFがない場合に追加する。全出力を `max_bytes` で制限し、両入力を閉じて成功した後で一時ファイルを宛先に置き換える。

`output.reject_when` があれば、更新後の状態と左右の行・印で拒否を先に判定する。真の場合は一時ファイルを破棄し、終了値65にする。`status` と、同じ状態型を持つ別の可変束縛の `output.rejected_state` を指定すると、その拒否時だけ状態を観測できる。容量や入出力の失敗の場合はこの束縛を更新しない。出力先はファイル書き込みの作用として検査する。`output.stdout_on_dash` と `output.stdout_used` は [単一入力と同じ出力規則](#読み取りと同時に出力する) を使う。標準出力に送る場合も、両入力が成功するまで一時ファイルに保持する。 [二つの入力と出力の扱い](DESIGN.md#二つの入力の独立した進行)・[マスクの適用例](../apps/line-mask/README.md)

### 読み取りと同時に出力する

同じ `fold_file` の `output` で、宛先、出力の最大バイト数 `max_bytes`、バイトを出力する式を指定する。宛先にはファイルの `path` か、標準出力を選ぶ `stdout:true` を指定する。たとえば `"output":{"path":20,"max_bytes":1073741824,"on_byte":[{"value":22,"when":23}],"on_end":[{"value":24}]}` は各バイトで条件23が成立したときに式22の値を出力し、最後に式24の値を追加する。`on_end` では最終状態を参照できる。`status` を使うと成功時は0、失敗時は初期状態と終了値に対応する状態コードを受け取れる。 `reject_when` を指定すると各更新後、`accept` を指定すると EOF の後に状態を検査する。途中で真になった拒否条件か、EOF で偽になった受け入れ条件は、一時ファイルを破棄して終了値65になる。 [順序、容量、失敗時の扱い](DESIGN.md#読みながら別のファイルに書き出す)

標準出力に送る内容は `max_bytes` の限度内で一時ファイルに保持し、読み取りと検査がすべて成功してから送る。作用照会では `stream_write` に現れる。この出力を行い得るネイティブ実行ファイルでは、パイプの受け手が閉じた場合も書き込みの失敗として扱う。送出自体に失敗した場合は入出力エラー74を返し、すでに受け手へ渡ったバイトは残る。`path` を指定する場合は、`stdout_on_dash:true` を加えて一文字の `-` も標準出力として使える。この場合は `stdout_used` に可変 `bool` 局所変数を指定すると、成功時に標準出力なら真、通常のファイルなら偽を格納する。失敗時はその変数の値を保つ。 [検査済みのCSVを送る例](../apps/gtfs-calendar-check/README.md)

`output.validation` で、変換に独立した検査を組み合わせられる。`initial` は検査の初期値、`state` は専用の仮引数、`update` はその状態と畳み込みの `byte` を使う更新式のID。必須の `accept` と任意の `reject_when` は検査の状態を読む真偽値の式。`enabled` は外側のスコープで一度評価し、省略時は検査を有効にする。 [評価順と発行条件](DESIGN.md#読みながら別のファイルに書き出す)

### 読み取りと同時に行を選ぶ

`line` を持つ `fold_file` の `output` に、宛先、容量、行を選ぶ条件を指定する。たとえば `"output":{"path":40,"max_bytes":1048576,"keep_line":42}` の42は、更新後の `state` と現在の行を参照できる真偽値の式。選んだ行の LF は入力にあった場合にだけ書く。`reject_when` と `accept` は状態だけを参照する。選択と受理に使う式は外部作用のない計算に限る。

`line.terminated` には新しい `bool` 仮引数を指定できる。区切りのLFがあったときに真になる。最後に区切りなしで借りる行では偽になる。行の更新と出力範囲の決定で参照できる。

`line.boundary` を指定すると、LFを区切りにするかを形式ごとの走査で決める。`state` と `initial` は同じレコード型、`chunk` は次の読み取り窓の `byte_view` とする。`update` は境界の状態と窓を読み、更新済みのレコードを返す。その `offset` フィールドは `size`。窓の長さを返すと続きを次の窓へ持ち越し、それ未満を返すとその位置のLFで区切る。LFを含めて消費した時点の状態を返す。`observed` があれば、区切りまでの状態を行の更新と出力範囲から参照できる。`fold_state` があれば、境界の更新は前のレコードまでの畳み込み状態を読み取れる。いずれも新しい読み取り専用の仮引数を指定する。範囲外やLF以外を指すオフセットは終了値65で棄却する。 [論理レコードの借用](DESIGN.md#一行ずつ借りる読み取り)

`output.line_range` に `{"start":43,"end":45}` を指定すると、行を選んだ後で `size` の開始位置と終端を評価する。両方の式から更新済みの状態、行、取り込んだ値を読める。終端は範囲に含めず、空の範囲も許す。範囲外または順序が逆なら状態コード65で今回の出力を破棄する。行を省く場合は範囲を評価しない。

`output.line_view` に式の ID を指定すると、選んだ行の指定部分を読み取り専用のビューとして返す。そのビューが現在の行から得られることを型検査時に確認する。行の先頭と終端を呼び出し側で計算する必要はない。空のビューを書き出す場合も入力にあったLFは保つ。`line_range` または `line_splice` との併用は `invalid_line_view`、別の入力から借りたビューは `invalid_line_view_origin` になる。 [標準関数が選んだ範囲を書き出す](../apps/line-trim/README.md)

`output.line_parts` は選んだ行の出力を順序付きで組み立てる。例えば `[{"kind":"decimal","value":43},{"kind":"literal","bytes":[9]},{"kind":"view","value":45}]` は、43の `size` を十進のバイト列にし、タブを挟んで45の読み取り専用ビューを書き出す。式は行の更新後に順番に評価する。各要素に `when` で副作用のない真偽値の式を指定できる。偽ならその要素を評価せずに省く。行の選択と行末のLFの扱いは従来どおり。ビューはその場で出力バッファへ渡すので、現在の行、取り込んだ読み取り専用ビュー、およびそれらから切り出した範囲を使える。要素は16個、定数バイトは合計4096バイトまで。数値の文字列と元のLFも出力上限に含める。他の出力範囲・置換との併用は拒否する。 [行番号を付ける例](../apps/line-number/README.md)

`output.line_splice` に `{"range":{"start":43,"end":45},"replacement":[110,117,108,108],"when":46}` を指定すると、選んだ行の範囲を `null` のバイト列に置き換える。省略可能な `when` が偽なら行全体をそのまま書き、範囲を評価しない。空の範囲への挿入と空の置換列による削除も扱う。置換列は4096バイトまでで、同じ出力に `line_range` と両方は指定できない。接頭部、置換列、接尾部、保存するLFの合計を出力上限に算入する。

`output.line_counts` に `{"kept":43,"skipped":45}` を指定すると、宛先の置換が成功した後で選択した行と省いた行の件数を受け取れる。どちらも畳み込みの外にある可変 `size` の束縛で、異なるIDを指定する。失敗時は元の値を保つ。

行を選ぶ出力に `on_byte`、`on_end`、`validation` を組み合わせると `invalid_line_output` を返す。`until` を含む出力も拒否する。読み取りと書き込みのパスは独立した効果として検証する。失敗時に `status` があれば状態コードと初期値を返し、既存の宛先を保つ。 途中の `reject_when` または最後の `accept` が拒否したときの状態が必要なら、`output.rejected_state` に同じ型の可変局所変数を指定する。拒否された場合だけこの変数に判定時の状態が入り、状態コードは65になる。成功、容量超過、入出力エラーでは変数を更新しない。 `status` と拒否条件の指定が必要で、状態コードや確定件数の変数とは別の変数を使う。 [出力の扱い](DESIGN.md#一行ずつ借りる読み取り)

#### 受け取った行ごとに標準出力へ応答する

`stdout:true` の行出力に `stdout_frame_max_bytes` を加えると、入力の一行に対する応答を用意し、次の論理行を処理する前に標準出力へ送る。 `keep_line` は真の定数を指定し、入力はLFで区切る。応答の上限は1〜16,384バイトで、末尾のLFを含む。全応答には従来どおり `max_bytes` が適用される。

一件分をバッファ上で組み上げ、内容内のLFと容量を検査する。不正な応答や未終端の入力では、その行の応答を送らず、処理の状態コードを65とする。`reject_when` による拒否でも当該行の応答を送らない。すでに送った応答は受け手に残る。標準出力の書き込み失敗の状態コードは74で、送信中に受け手が閉じた場合は送信済みのバイトも残る。

この出力は名前付き宛先、任意のレコード境界、EOFの `accept`、行数の確定値、キー別集計と併用できない。 `stdin_max_bytes` と合わせると、接続を開いたまま入力するクライアントでも、累計の入力と出力を制限できる。 [接続を開いたクライアントの実行試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/file_folds/test_stdout_frames.py)

#### 解析した行を更新と出力で共有する

`line.projection` に `{"binding":42,"value":43}` を指定できる。`value` は現在行、宣言した `line.captures`、更新前の所有状態から計算する純粋で全域的な式。最初の行では初期状態を受け取る。現在行を元とする `borrowed_record` を返す。更新済みの状態、直前行、終端フラグ、行番号、境界観測、索引の捕捉は準備式のスコープに含めない。 [借用元の規則](DESIGN.md#同じ入力を借りるレコード)

各論理行で更新より先に式を一回評価する。同じ読み取り専用の `binding` を、更新式とその行の出力選択から使える。読み取り窓をまたいだ行も一つの論理行として扱う。 `until`、`reject_when`、`accept`、末尾の出力、キー別集計の描画、境界計算には束縛を渡さない。 [値の抽出](../apps/jsonl-get/README.md)・[前半と後半を使うマスキング](../apps/jsonl-redact/README.md)

### 借用したキーで件数を集計する

行の `fold_file` の出力で `keep_line` と `line_range` を選び、`count_keys` を指定する。選んだ範囲は現在行から借りる。`count_keys` の `max_keys` は異なるキーの数（1〜16,384）、`max_key_bytes` は保持するキー本体の合計（1バイト〜8 MiB）。空のキーも一つに数える。範囲が行の外にある場合や、上限を超える場合は終了値65になる。

`count_keys.key` は `byte_view`、`count_keys.count` は `size` の引数ノード。入力全体と最終の `accept` が成功した後、キーの符号なしバイト順で `count_keys.parts` を一回ずつ評価する。各項目は行の `line_parts` と同じビュー、十進整数、固定バイトのいずれか。参照できる局所値はキーと件数に限り、使う区切りと終端も項目で指定する。集計を使う場合は、通常の `line_view`、`line_splice`、`line_parts`、`line_counts` を同じ出力に指定できない。容量の上限と配置は同じファイル出力規則を使う。 [CSVとして発行する例](../apps/csv-key-count/README.md)

### バイト列とファイルで同じ計算を使う

`byte_view` からレポートを返す公開関数に、引数なしの初期化関数、1バイトの更新関数、必要な終端計算を用意する。同じモジュールから、一つの `path` を受け取って同じ型を返す関数も公開し、空の本体と戻り値の Hole を置く。この関数を保持要求の対象にし、`delegation:{"function":52,"max_buffer_bytes":1048576}` でバイト列の公開関数と入力バッファの上限を指定する。

`implement_delegation` が、ファイルの各バイトに元の更新を適用し、同じ初期化関数と終端計算を呼ぶ実装を構築する。片方だけで別の初期値や終端計算を使う編集は、保存した委譲条件で拒否される。ファイルの読取りは通常の読取り上限と効果の検査を受ける。 [同じ初期化を使う試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/file_folds/test_projected_equivalence.py)

同じ委譲条件に `output` を加えると、入力・出力の二つの `path` を受け取り、`i32` を返す実行入口を構築できる。`accept` はレコードの真偽値フィールド、`fields` は保存する `i32` のフィールド ID を出力順に並べる。受理した入力を一度読み、数値を一行ずつ指定のパスに保存し、成功すると0を返す。受理しなかった入力は65を返し、既存の出力を保持する。ファイルの読み書き自体の失敗には通常の終了状態を使う。

```json
{"kind":"requirement","retained":true,"statement":"受理した入力の観測値を保存する","targets":[70],"delegation":{"function":52,"max_buffer_bytes":1048576,"output":{"accept":61,"fields":[62,63,64]}}}
```

公開関数の保持条件と組み合わせると、Kernel が走査・終端計算の共有と、指定した結果項目の出力への対応を検査する。項目を定数や別の値に差し替える編集は、保存した委譲条件から外れるため確定を拒否する。出力の項目や順序を変える場合は、新しい委譲条件を承認する。 [出力の対応を検査する試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/file_folds/test_projected_equivalence.py)

共有する初期化・更新・終端関数の参照先を変更した場合は、同じ編集バッチの最後に既存の条件 ID で `implement_delegation` を実行できる。Kernel は、確定済みの版で条件を満たし、今回のバッチで内部を編集していないファイル入口だけを再生成する。関数・引数・本体・戻り値の ID は引き継ぎ、生成部分は新しい参照先に合わせる。既存の検証条件は通常どおり適用する。 [再生成と拒否の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/file_folds/test_projected_equivalence.py)

### 一度のファイル読み取りで複数の結果を構築する

```json
{"op":"implement_file_reductions","function":31,"reducers":[{"field":22,"initial":-1,"update":17},{"field":23,"initial":0,"update":21}],"max_buffer_bytes":32768}
```

`apply` または `deliver` の編集に渡す。対象は `path` 一引数と空の本体を持ち、戻り値の Hole がスカラーのレコード型である関数。各フィールドについて初期値と `(フィールド型, i32) → フィールド型` の既存の更新関数を指定する。Kernel が一つの `fold_file` を組み立て、同じバイトを各更新に渡す。関数、レコード、Hole の ID を維持し、応答の `refactorings[].implemented_file_reductions` に `function`、`fold`、`fields` を返す。型・作用の制約に違反する更新、フィールドの欠落や重複は拒否する。 [ネイティブ実測](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FILE_FOLD_SCHEDULE.md#一回の読み取りで複数の集計を作る)

### ファイル効果を照会して保存条件にする

公開関数の呼び出し先を探すときは、MCP または `mizume call` の `overview` で、`view:"public_api"` と `for_call` を使う。確定版で宣言と作用を照合し、保存上の変更は行わない。後続リビジョンへ同じ制約を引き継ぐには、保持要求の `allowed_file_effects` を使う。 [照会の入力・応答](AGENT_INTEGRATION.md#型とファイル作用で呼び出し先を探す)

MCP またはシェルの `overview {"names":["facade"],"include_file_effects":true}` は、関数ごとに `file_effects` を返す。`read` と `write` は、それぞれ到達し得る読み取りと書き込みを示す。`pending` は到達する Hole の情報。どの項目も、操作のある `function`、`operation`、間接呼び出しの場合は最初の `first_call` を持つ。`file_effect:"write"` または `"read"` で該当する関数を絞り込める。名前・モジュール・`after` で範囲を絞る方法も使える。

```json
{"kind":"requirement","statement":"入力を読むが書き換えない","targets":[52],"retained":true,"allowed_file_effects":["read"],"exit_code":null}
```

`targets` に関数 ID を指定すると、その関数を検査する。空の許可リスト `[]` は読み書きの両方を禁止する。保持した条件は呼び出し先の編集にも適用される。逸脱を含む変更は `file_effect_not_allowed` で拒否する。診断の `file_effect` は対象関数・逸脱の種類・証拠を持つ。許可リストの項目を `{"effect":"write","parameter":6}` と書くと、対象関数の仮引数 6 を由来とする書き込みに限定する。複数の項目を並べると許可の和集合になる。文字列の `"write"` は引数の由来を問わず書き込みを許可する。許可外の引数を使い得る変更は `file_path_not_allowed` で拒否し、診断にその仮引数 ID を返す。`check` と `verify` は、まだ Hole を含む条件を `pending_file_effects` に含める。`verify` の `structural` に入るのは確認できた条件。ネイティブ検証付き編集の `verified_requirements` は従来どおり実行条件を示し、未確定のファイル効果条件があれば別のフィールドに返す。

真偽値の特定の入力にだけ条件を課すには、`allowed_file_effects` に次のオブジェクトを指定する。`targets` は関数一つ。`when.parameter` はその関数の `bool` 仮引数 ID。`allow` には `"read"` と `"write"` を指定でき、空なら両方を禁止する。

```json
{"kind":"requirement","statement":"保留時はファイルを開かない","targets":[52],"retained":true,"allowed_file_effects":{"when":{"parameter":6,"equals":true},"allow":[]}}
```

Kernel はその値を前提に分岐と呼び出しをたどり、条件式自身が行う操作も検査する。確定できない分岐は両側を調べる。実行入口では、別の分岐だけが呼ぶ外部コードでも、リンク時に初期化処理が組み込まれる可能性があるため未確認とする。保持契約として未確認の間は発行できない。`for_call.require_retained` の無条件の照合と、`enforce_file_policy` の修復には従来の配列形式を使う。 [保留経路の実測](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/DEFERRED_RELEASE.md#条件を作用の契約として表す)

モジュール ID を `targets` に指定すると、Kernel が各リビジョンの公開関数を選ぶ。将来公開した関数も同じ要求で検査される。複数の関数でパスの役割を共有する場合は、次のように0始まりの位置を使う。指定した位置はすべての対象関数で `path` 型を要する。モジュールを含む要求では、個別の仮引数 ID を使う `parameter` に代えて `argument` または作用の種類を使う。

```json
{"kind":"requirement","statement":"入力は第1引数から読み、出力は第2引数に書く","targets":[52],"retained":true,"allowed_file_effects":[{"effect":"read","argument":0},{"effect":"write","argument":1}]}
```

公開が追加された結果、許可外の作用やパス引数の不一致が生じる変更は確定前に拒否する。未完成や外部呼び出しのため確認できない条件は `pending_file_effects` に入る。厳密な `verify` は未確認の条件を拒否する。`deliver` は、保持したファイル効果や委譲条件が未確認なら、要求 ID と `pending_condition` を返し、発行前に止める。モジュールの公開関数が0件の間も要求を保持できる。 [200関数と後続の公開追加](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/API_PRESENTATION.md#新しい公開関数にも同じ作用の制約を適用する)

`overview` の `include_file_paths:true` は、`file_paths.read` と `file_paths.write` に仮引数ごとの証拠を追加する。各効果の `count` は全由来数、`origins` は最大 8 件。`parameter:null` は由来が未確定。実行時のファイルの同一性はこの照会の対象外。

#### ファイル効果の方針を適用する

`{"op":"enforce_file_policy","requirement":80}` は、現在の作業版の要求 80 の許可条件を使う。許可外と判明した直接のファイル操作では、実行する関数自身の許可引数が一つなら、パスの `read` をその引数に付け替える。呼び出し先の仮引数が一種類のファイル効果だけに流れる場合は、条件の対象となる呼び出し元で、その実引数の `read` を付け替えられる。JSON Lines のトランザクションや `apply` で、条件を追加する編集の直後に使える。`apply` に `verify:true` を指定すると、変更後の既存の実行条件も確定前に検証する。

`routed_file_operations` は変えた直接操作数。`routed_call_arguments` は付け替えた呼び出し引数数で、0 件なら省略する。計算式の評価を消す場合、許可先が複数ある場合、判断できない経路や Hole が残る場合は、確定せずに診断を返す。引数を付け替える条件と保証の範囲は設計文書に記載する。 [呼び出し先を共有する場合](DESIGN.md#ファイル効果を保存する契約)

### 読み取り上限を実行入口で指定する

要求の `file_read_limits` に、受け入れる最大バイト数と、任意で実行入口の `path` 仮引数 ID を指定できる。たとえば入口 52 の仮引数 6 に 1 MiB の上限を付ける。

```json
{"kind":"requirement","statement":"入力を 1 MiB まで読み込む","targets":[52],"retained":true,"file_read_limits":[{"parameter":6,"max_bytes":1048576}],"exit_code":null}
```

`targets` には現在の実行入口のみを指定する。既定の `scope:"per_read"` は読み込み一回ごとの上限。`scope:"per_invocation"` は一回の実行中の累計上限。どちらの値も 0 以上 4,294,967,295 以下。`parameter` を省くと、一回の上限はすべてのパスにかかり、累計の残量は異なる引数由来の読み取りにも共通になる。たとえば `{"max_bytes":1048576,"scope":"per_invocation"}` は、すべての読み取りを合わせて 1 MiB まで受け入れる。

同じ引数・同じ範囲に複数の要求がある場合は最も小さい上限を使う。共通の条件と引数別の条件がある場合は両方を適用する。コンパイラが引数と読み取り予算を一緒に渡すため、後で追加した呼び出し先でも実際に読み込む段階で同じ条件を使う。超過した入力は終了コード 65。一回の上限の指定がなければ 8 MiB を適用する。`byte_buffer` の確保上限は8 MiBで、指定した読み取り上限が大きくてもこの型の上限を適用する。 [実装と保証範囲](DESIGN.md#バイトバッファとファイル)

保持した読み取り上限を承認版から引き継ぐ発行では、パス引数の元のコマンドライン上の位置を使う。仮引数を並べ替えた場合も、同じ位置を以前より緩い上限で読む候補は拒否する。

### 指定された根から相対名で読む

`with_directory_input` には `path` の式、利用する `body` のブロック、失敗時の `on_unavailable` のブロックを指定する。下の例で、66は `with_directory_input` のID。直下または間接の子ブロックにある `byte_buffer` は `relative` で66を指定する。70は相対名を表す `byte_view`、71は期待サイズを表す `size`。72は読取り結果を受ける、すでに宣言した可変の `i32`。取得に成功した場合、`close_status` を指定した可変 `i32` に、スコープの終了時に成功0または失敗74を返す。

```json
{"kind":"with_directory_input","path":64,"body":67,"on_unavailable":68}
{"kind":"byte_buffer","name":"contents","relative":{"directory":66,"name":70,"length":71,"status":72}}
```

任意の `max_read_bytes` には `size` 型の式を指定できる。ディレクトリを開く前に一度評価し、そのスコープから行う全ての相対読取りとEOF確認を累計する。入口にパス別または実行全体の読取り上限があれば、同じ読取りをそちらの予算にも計上する。スコープを開き直しても入口の残予算は引き継ぐ。 [実行入口の読み取り上限](#読み取り上限を実行入口で指定する)

`relative`、`source`、`range` のうち一つを選ぶ。名前は最大1,023バイトのASCII表示文字で、`/` で区切る。空の要素、`.`、`..`、バックスラッシュは拒否する。読み取りはOSの根付き相対解決に任せ、根からのシンボリックリンクを拒否する。開いた通常ファイルのデバイスが根と同じで、リンク数が1であることを確認する。Linuxではマウント越えを拒否する。ファイル名の同一性は利用先のファイルシステムの規則に従う。OSが指定の相対解決を拒否したときに、通常の名前解決へ切り替えることはない。特殊ファイルは開いた記述子の型検査で拒否する。

状態は成功0、無効な相対名・欠落・データや予算の違反65、領域確保の失敗66、入出力の失敗74。不成功のとき局所バッファは空になる。許可する関数のファイル作用では、たとえば `{"effect":"read_relative","parameter":5}` が仮引数5に由来する根を許可する。効果を明示した保存条件は、通常の `read` と区別して検証する。

### 同じファイルから指定範囲を読む

`with_file_input` は `path` の式から通常ファイルを読み取り専用で一度開く。`extent` には `size` 型の仮引数ノードを指定し、開いた際の長さを `body` の中で参照できる。次の例で、66は `with_file_input` 自身のID。70は開始位置、71はバイト数を返す `size` の式。

```json
{"kind":"with_file_input","path":64,"extent":65,"body":67}
{"kind":"byte_buffer","name":"section","range":{"input":66,"offset":70,"length":71}}
```

`range` 付きのバッファは指定長のバイトを所有する。`source` と `range` はいずれか一つを使う。`range.input` が指す範囲を終了した後の参照と、範囲外の `extent` の参照は構造検査が拒否する。開いた入力自体は、引数や戻り値にできない。

`offset` が取得した長さ以内で、そこから `length` が収まることを検査する。この読み取りに使う予算は [実行入口の読み取り上限](#読み取り上限を実行入口で指定する) とバッファの8 MiB上限で決まる。入力ファイル自体はそれより大きくできる。範囲外や予算超過は65、領域を確保できなければ66、通常ファイルを開けない、指定長を読み切れない、または閉じられない場合は74で終了する。読み切る前のバイトをバッファとして利用することはできない。 [範囲読み取りとファイルの同一性](DESIGN.md#バイトバッファとファイル)

`with_file_input` の `path` に代えて、ディレクトリに対する `relative` を使える。`directory`、`name`、`length`、`status` は相対読取り付きバッファと同じ型。開いた通常ファイルの初期サイズは期待長と照合する。失敗時は状態を格納して本体を省き、成功時は同じ記述子を本体の範囲読取りに使う。

```json
{"kind":"with_file_input","relative":{"directory":66,"name":70,"length":71,"status":72},"extent":65,"body":67}
```

成功して本体に入るときの状態は0。本体から正常に戻ると、同じ記述子で長さと期待末尾からのEOFを確認し、記述子を閉じる。本体が状態を非0に変更した場合はその値を保持し、0の場合は終了確認の結果を格納する。EOF確認に使う1バイトは、終了確認時に根の共通予算へ計上する。範囲読取りの費用も同じ根の予算に計上する。全範囲から処理結果を得る場合は、利用側が必要な全範囲を読んだことと終了時の状態を確認する。途中の `byte_buffer.range` が最後まで読み取れない場合は入出力エラー74で処理を止める。

### 成功時に出力ファイルを置換する

処理が途中で書き込みを要求してから失敗しても出力を維持するには、要求の `publish_output_on_success` に実行入口の出力 `path` 仮引数を指定する。

```json
{"kind":"requirement","statement":"失敗時は出力先を維持する","targets":[52],"retained":true,"publish_output_on_success":7}
```

一つの実行入口に一つ指定できる。Kernel は直接と間接のファイル書き込みを調べ、すべてが選んだ引数を使うことを確認する。外部 C 呼び出しや書き込み先を確定できない処理にはこの条件を適用できない。`save_bytes` は内容をメモリに保持する。`fold_file` と `fold_line_pair` の出力は、宛先と同じディレクトリの一時ファイルに書く。実行入口が戻り、プロセスが終了コード0になる場合に、最後に成功した書き込みの内容で出力を置換する。それまで宛先を読み取る操作には既存の内容が見える。明示したエラー終了や、読み取り・配列の範囲などの実行時エラーが起きた場合は、一時ファイルを破棄して既存の出力を維持する。

畳み込みが `stdout:true` または `stdout_on_dash:true` を使う場合、`incompatible_output_commit` を返す。この要求は選択したファイルの置換に適用する。別の標準出力・標準エラーへの書き込みは、実行した時点で観測される。

`retained:true` で保存し、発行の `preserve_from` に承認版を指定すると、条件の削除や、保護する実行引数の位置が変わった候補も拒否できる。 [動作と資源の範囲](DESIGN.md#バイトバッファとファイル)・[ネイティブ回帰試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/files/test_output_writes.py)

#### 入力への上書きを拒否する

`save_bytes` の `protect_inputs:[14,15]` は、保存時に保護する `path` 型の式を16個まで指定する。一時ファイルの書込みとクローズが成功した後、置換直前に宛先と各入力の実体を照合する。宛先が同じデバイスとinodeの入力を指す場合、一時ファイルを破棄し、終了値65と `{"error":"output_input_alias"}` を返す。親ディレクトリや末端のシンボリックリンク、ハードリンクによる同一性も対象にする。

同じ名前空間に存在する入力を指定する。存在しない宛先には新しいファイルを作成できる。入力の消失、ダングリングリンクなどにより実体を照合できない場合は74で終了する。検査の前提は入力と宛先の名前が処理中安定していること。`protect_inputs` を指定した入力へのメタデータ照合は読取り作用に含める。バイトの読取り予算は消費しない。拒否の診断は標準エラーへの書込み作用に含める。

遅延確定を指定した入口では、最後に成功した書込みの内容と保護対象を一緒に用いる。後続処理が非ゼロで終了した場合は一時出力を破棄し、その終了値と診断を返す。入口が成功した場合に置換直前の照合を実行する。後から同じ宛先へ別の保存や畳み込みが成功すると、最後に成功した書込みの保護指定が適用される。 [即時保存](../apps/release-diff/README.md)・[遅延確定](../apps/tar-manifest/README.md)

#### 宛先を通常ファイルに限定する

`save_bytes` に `regular_destination:true` を指定すると、一時ファイルを閉じた後の置換直前に、宛先の末端を検査する。通常ファイルと未作成の宛先を許可し、シンボリックリンク、名前付きパイプ、ディレクトリなどがあれば終了値65と `{"error":"output_not_regular"}` を返す。末端のリンク先は調べない。入力保護を併用すると、通常ファイルと確認した宛先の実体を入力とも照合する。

遅延確定では、最後に成功した書込みの設定を使う。宛先のメタデータ照合は読取り作用に含み、読取り予算のバイト数を消費しない。拒否の診断は標準エラーへの書込み作用に含める。実行中は入力と宛先の名前を安定させる。

### 保存済み入力を再利用して関数例を追加する

既存例 38 の 0 番目の引数を利用し、公開関数 52 を異なる引数順で検査する例。JSON Lines のトランザクション中にこの操作を送るか、MCP・シェルの `apply` の `edits` に含める。

```json
{"op":"derive_example","from_requirement":38,"function":52,"statement":"同じ入力で新しい公開関数を検査する","inputs":[4,{"from_input":0}],"expected_result":27,"retained":true}
```

`from_requirement` は現在の作業版にある関数例、`function` は新しい試験対象の公開関数または C 公開宣言の ID。`inputs` を省略すると、バイト列と出力バッファの条件を含む元の引数を同じ順で使う。引数を変更する場合は、通常の値と `from_input` を新しい順で並べる。同じ参照は繰り返し指定できる。`expected_result` を省略すると元の戻り値の期待値を使う。依存先を差し替える場合は `substitute` を明示する。`retained` の省略時は通常の編集可能な要求になる。

Kernel は元の入力の内容と型を引き継ぎ、新しい要求 ID を割り当てる。元の要求はそのまま残る。存在しない入力位置は `invalid_example_input` で拒否する。新しい呼び出しの引数と戻り値は通常の型検査を受ける。MCP の `apply` に `verify:true` を加えると、新旧の保存条件が合格してから確定する。

### 承認した参照実装から保持例を引き継ぐ

新しい API が旧版の入力について詳細レコードを返すとき、`inherit_reference_examples` で承認済み実装から期待値を観測できる。`source_entry` には確定版のスカラー戻り値を検査する公開関数または C 公開宣言、`function` には詳細レコードを返す作業版の公開関数を指定する。旧関数を直接呼ぶ保持例を使う。入力はスカラーとバイト列、出力バッファを指定できる。

```json
{"op":"inherit_reference_examples","source_entry":31,"function":52,"reference_commit":"0123456789abcdef0123456789abcdef01234567","reference_snapshot":"approved.spg.json","reference_function":21,"legacy_field":7,"reference_fields":[{"reference_field":7,"field":46},{"reference_field":8,"field":47}],"statement":"承認した参照実装の状態と消費量を保持する"}
```

`reference_commit` は選定したローカル Git コミットの完全な ID。`reference_snapshot` はそのコミットに通常ファイルとして登録された同じディレクトリの JSON スナップショットで、作業ツリーのファイルは使わない。`reference_function`、`legacy_field`、`reference_field` は参照 SPG の ID。作業版の各戻り値フィールドに、参照側の同じ型のフィールドを一つずつ対応付ける。どの参照版と対応を承認するかは利用側が決める。

Kernel は保存済み入力で参照を実行し、`legacy_field` と出力バッファが保存条件に合った場合、観測した詳細値と元の入力・出力条件を新しい保持例にする。観測が旧条件を満たさない編集は `reference_observation_mismatch` で失敗する。参照が外部 C に依存するときは、通常のネイティブ検証と同じ版固定アーカイブを実行環境に用意する。応答の `reference_commit`、`reference_function`、`fixture_source` は観測元を示し、`observed_examples` と `inherited_examples` は照合と登録の件数を示す。`verify:true` または `deliver` では、新しい期待値に作業版の実装が合うかも検証する。 [zlib の実測](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/ZLIB_COUNTS.md#承認した参照実装から詳細値を引き継ぐ)

### 依存先を差し替えて公開関数を検査する

戻り値条件に `"substitute":{"function":21,"replacement":35}` を付けると、その例の実行中、対象関数が直接または間接に呼ぶ公開関数 21 の実装を 35 に差し替える。双方の引数の順序・型と戻り値の型が一致し、入力に `i32`、`bool`、`size`、`byte_view`、戻り値に `i32`、`bool`、`size` を使える。検査対象と 21、また 21 と 35 はそれぞれ別の関数にする。35 はテスト用の非公開関数にもできる。到達するテスト用実装には通常の関数例と同じスカラー演算・実行時間の制限がかかる。

たとえば料金関数の通常実装が加算、テスト用実装が減算なら、加算を利用側に複製した変更を、差し替え時の戻り値で検出できる。これは指定入力で観測した結果を検査する。異なる呼び方が同じ値を返す場合もあり、呼び出し回数・全入力での委譲を保証するには別の条件が要る。

Kernel は差し替えの組ごとにテスト用モジュールをビルドし、同じ組・対象・入力の実行を共有する。LLVM の内部エイリアスで指定した関数への参照先を切り替え、SPG は保持する。別の組の例、通常条件、実行ファイルと動的ライブラリはそれぞれ自身の実装でビルドする。応答の `function_checks` と確定時の失敗診断には、使った差し替えと実測値が入る。[LLVM のエイリアス](https://llvm.org/docs/LangRef.html#aliases)

## 戻り値の失敗から整数定数の修正候補を求める

公開関数の戻り値が保存例と異なると、`verify` は条件に合う場合に `literal_repairs` を返す。各項目の `function` は対象関数、`checked_examples` はその関数について照合した保存例の件数。`alternatives` の各項目は対象関数内の定数 1 個を個別に変更する候補を表す。たとえば `{"literal":17,"current":-3,"value":3}` はノード 17 の整数を −3 から 3 に替えると、その関数の全保存例に合うことを示す。別の定数でも成立する場合はそれぞれ返す。複数の値が成立する箇所では `value` の代わりに `residue` と `modulus` を返す。32 ビットのビット列を符号なし整数とみたとき、指定の法でその剰余に等しい値が候補になる。

対象は本体の文が空で、結果式と呼び出し先を整数加減算、定数、引数読み取り、直接呼び出しで追える関数。Kernel は各定数を 1 増やした場合の戻り値の変化量を式から求め、保存した期待値とネイティブ実行の差から、32 ビットの折り返しを含む方程式を解く。呼び出し先の実装と他の定数は固定する。合格済みの例を含む同じ関数の全例が整合することが条件。解析は式の深さ 48、訪問する式の総数 4,096、同時に追跡する定数 8 個、返す関数 8 件までとする。解析の対象外や上限に達した関数では候補を省略する。

依存先を差し替えた保存例がある場合、その実装を使って式の変化量を計算する。同じ差し替えの中で期待値と実測値の差が食い違えば、その関数の定数一つで全例を満たす解はない。組ごとに求めた解の共通部分だけを候補とする。ある定数が一つの組で戻り値に影響しない場合、その組が合格していれば定数の値を制限せず、失敗していればその位置を除く。たとえば二つの定数の合計だけで両者を区別できないとき、その差も検証する利用例を加えると修正位置が一意に決まる場合がある。

照会時点の SPG は保持される。どの定数を変更できるかは要求の意図で決まる。候補を選んだら同じリビジョンで `apply` の `verify:true` を使い、他の関数を含めて保存条件を検査する。候補が対象関数の例を満たしても、呼び出し側の条件に違反すれば確定を拒否する。

### 一意な修正の検証付き適用

`{"revision":7,"edits":[{"op":"repair_literal"}]}` を MCP またはシェルの `apply` に渡すと、Kernel が保存例を実行して候補を求める。失敗した関数が一つで、その関数の修正位置と値が上記の探索範囲で一意な場合に限り、定数を変更し、すべての保存済みネイティブ条件を再実行して確定する。`literal_repair` は関数 ID、定数 ID、変更前後の値、その関数の保存例数を返す。`verified_requirements` に実行で合格した要求 ID が入り、通常の確定時検査も適用される。この操作を選ぶことは、呼び出し先や API の政策を保ったまま対象関数の整数定数を合わせるという修正範囲を指定することになる。

MCP・シェルの `verify` は、失敗した公開関数が一つで、対象関数の保存例から修正位置と値を一意に選べた場合、`suggested_call` にそのまま送れる要求を付ける。例えば `{"tool":"apply","arguments":{"revision":7,"edits":[{"op":"repair_literal"}]}}`。読み取りの段階では状態を保持する。エージェントが修正範囲を承認して送信した時点で Kernel が再計算し、他の関数を含む全保存条件を検査する。別条件に反すれば確定を拒否し、前提が古くなれば `stale_revision` を返す。成功時の `verified_requirements` と `revision` が検証と確定の対象を示す。

MCP・シェルではバッチの唯一の編集として指定する。JSON Lines では `begin` 後の作業版に `{"op":"repair_literal"}` を送り、内容を確かめて `commit` できる。後から作業版を編集した場合、返された実行結果の対象は修正直後の作業版。合格済みなら `no_failing_function_example`、対応範囲に解がなければ `no_literal_repair`、失敗関数・位置・値が複数なら `ambiguous_literal_repair` を返す。他の要求が新たに失敗した場合はその診断を返す。いずれの失敗でも修正前の状態を保持する。保存例のない入力に対する正しさは用途ごとの追加検証で判断する。

### 過去の合格版から式を復元する

`{"revision":4,"edits":[{"op":"repair_from_snapshot","reference":"passing.spg.json"}]}` を MCP・シェルの `apply` に単独で送る。JSON Lines では `begin` 後に同じ編集を作業版へ送り、結果を確認して `commit` できる。参照ファイルにはプロジェクトと同じディレクトリにある通常の `*.spg.json` のファイル名を指定する。Kernel は古いリビジョン、ID の範囲、識別子追跡を有効にした場合は割当の同一性を確認する。手動で指定する場合は同じプロジェクトから保存した版を選ぶ。

現行版で失敗する公開関数例のうち、少なくとも一つの要求が参照版と同じ ID・内容を持ち、参照版の全実行条件が合格することを確認する。各失敗例から関数本体と呼び出し先をたどり、依存先の差し替えも適用する。すべての失敗例が到達し得る変更済みの式を候補にする。比較には同じ ID・式の種類・順序付きの子 ID を必要とし、Hole は除く。参照版にある失敗例については当時も同じ関数内から到達できた式に限る。到達性は構造上の判定で、実際に通った分岐の記録は使わない。

C 公開宣言の保存例では、同じ宣言 ID から両版の実装へたどる。シンボル、署名、出力の指定が同じで呼び出す関数だけが変わっていれば、その宣言を元の関数に結び直す案も調べる。候補は保存した C 入口から検査する。 [CRC32C の公開入口の復旧](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CRC32C_BENCHMARK.md#c-公開入口の復旧を引き受ける)

候補を一つずつ現行版のコピーで元に戻し、構造・型と現在保存されているすべての実行条件を検査する。合格が一つならそのノードを復元する。一式で全失敗例に影響できず、別々に修復できる場合は、同時に復元する案を調べる。対象は参照版で同じ場所にあった数値・真偽値の定数と二項演算。合格例を含め、同じ関数例に影響する候補は同じ組として扱う。各組で一式の合格候補が一つに決まり、全組を適用した後で現在のすべての実行条件に合格することを求める。候補上限は全組で 8。複数式の応答には `nodes` が入り、単独の修復には `node` が入る。`snapshot_repair` にノード ID、参照リビジョン、候補数、構造検査を通りネイティブ試験に進んだ候補数を返す。`verified_requirements` に合格した実行条件の ID が入る。手動の要求は自動採点の対象外。

共通の依存範囲にある候補が定数または二項演算の 2～4 式に絞れ、単独候補の試験がすべて終了しても合格がない場合は、二式を組にして全組を最大 6 件検証する。一つの組だけが保存条件をすべて満たしたときに確定する。成功時の `pair_trials` は実行した組の件数。`native_trials` は単独と組の合計。複数の組が合格する場合は `ambiguous_repair_pair` と `repair_pair` を返す。 [XXH32 での検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/HISTORY_RECOVERY.md#同じ公開関数にある複数の式を復元する)

一式の候補が 9〜64 件で定数と二項演算だけの場合、失敗した関数例を最大 8 件、入力のバイト列は計 8 MiB 以内で再実行し、式が評価されたかを記録する。計測で得た戻り値がすべて通常実行と一致したとき、一つでも失敗例で評価されなかった式を一式の候補から除く。残る候補が 8 件以下なら現在の保存条件すべてを検査する。成功時は `coverage.cases` と `coverage.excluded` に観測した例と除いた式の件数を返す。複数の式を同時に変えると到達する経路も変わり得るため、この観測は組の探索には使わない。 [24 候補での検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/HISTORY_RECOVERY.md#実行経路で単独の修復候補を絞る)

静的な依存関係から独立が確認できる故障が複数あり、候補全体が 9〜64 件の場合は、各組の失敗例を一件ずつ観測する。同じ上限と検査を使い、組ごとに単独の候補を絞る。合格中の利用側が複数の候補に依存している場合は、実行経路だけから組を分離しない。確定する版はすべての保存条件で検証する。 [二組による検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/HISTORY_RECOVERY.md#独立した回帰で実行経路を併用する)

複数解なら `ambiguous_snapshot_repair` に各候補 ID を返す。候補が上限の 8 件を超える場合は `repair_search_limit`、全候補が不合格なら `no_snapshot_repair`、共通の失敗例がなければ `no_matching_regression_example`、現在の関数例がすべて合格なら `no_failing_function_example` を返す。候補の実行が信号終了・時間超過などで判定不能なら確定を見送る。失敗時は編集前の状態を保持する。保存例だけで区別できない挙動については、利用側の追加検証が必要になる。

候補がちょうど二つ残ったとき、失敗例の対象に引数が 1～2 個ですべて `bool` の公開関数があれば、Kernel は最初の該当例の関数・差し替え条件を使い、両候補のコピーで全引数組み合わせをネイティブ実行する。具体的な戻り値が分かれた最初の入力について、両候補の診断に `distinguishing_example` を付ける。`function`・`inputs`・指定時の `substitute` は共通で、各 `observed` がその候補での戻り値を示す。たとえば引数 `[true,false]` で一方が `true`、もう一方が `false` を返すなら、その入力で要求される値を決めれば候補を選べる。

真偽値の試行で区別できない場合は、同じシグネチャと差し替え条件を持つ参照版の関数例を最大 4 件調べる。実際の戻り値が分かれたときは、`distinguishing_example` に入力元の `reference_requirement`、`input_count`、`reference_expected`、候補で観測した `observed` を返す。Git の `recover` では固定する参照を `recovery_reference` に返す。追加試験が成立しないときは候補 ID を返し、照会で作業版や保存条件を変更しない。

確認した過去の例を修復と同じトランザクションで保持するには、`repair_from_snapshot` に `"retain_example":{"from_requirement":ID}` を指定する。Git の `recover` では `"retain_example":{"reference_commit":"COMMIT","example":{"from_requirement":ID}}` を使う。選ばれた参照のコミットが異なると拒否する。以前とは異なる `expected_result` を選ぶときは、意図を表す `statement` も渡す。付け加えた例を含む全実行条件で一意の修復を検証し、同時に保存した例の ID を `snapshot_repair.retained_example` に返す。 [XXH32 での再現](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/HISTORY_RECOVERY.md#候補を区別する過去の入力を参照する)

過去の例でも区別できず、二候補が残る場合は、現在の保持付き失敗例を一件選び、`i32`・`bool`・`size` の引数を変えた入力を最大 8 件試す。単独の引数を変える試行に加え、真偽値の引数が二つ以上あれば先頭の二つを同時に反転する。両候補の戻り値が異なった入力は、`distinguishing_example` に `revision`、`from_requirement`、各 `observed` と、1 引数なら `with_argument`、2 引数なら `with_arguments` を返す。真偽値だけの組み合わせを試す場合も、二つの引数を変更して保持例から作った入力はこの形式で返す。

診断から結果を選んで保存するには、現在の例の ID と変更する引数、明示的な `expected_result` と `statement` を `retain_example` に含める。`with_arguments` には異なる 0 始まりの位置を二つ指定する。変更する値の型を維持し、元のバイト列など残りの入力は Kernel が再利用する。Git の `recover` は質問に含まれた `revision` と `recovery_reference` も要求する。

```json
{"revision":12,"retain_example":{"reference_commit":"COMMIT","example":{"from_requirement":735,"with_argument":{"position":1,"value":1},"expected_result":17,"statement":"既定のハッシュはシード 1 の場合も変えない"}}}
```

この探索は候補の違いを示す具体例を探す。候補が同じ結果を返し続けた場合も同値性は判定せず、未確定のまま候補 ID を返す。 [ネイティブ検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/HISTORY_RECOVERY.md#現在の入力から候補を区別する質問を作る)

### 確定直前に現在の合格版から回帰を修復する

通常の構造編集に `"verify":true,"repair_from_base":true` を指定すると、最初の検証で回帰を見つけた時点で、Kernel が作業版と現在の確定版を比較する。失敗した関数例はすべて確定版から内容を変えずに保持されたものとし、確定版の保存例も全件実行して合格を確かめる。一意な復元で作業版の全保存条件を満たせる場合は、その編集と元の編集を同時に確定する。`snapshot_repair` に参照リビジョン、修復箇所、検査した候補を返す。単独・二箇所の復元や、実行例の依存が分かれる複数故障で合格案が複数残った場合は、承認済みの同値性・事後条件も照合する。独立した組でも証明は複数の組に及ぶため、8 件までの個別候補からできる最大18通りの組み合わせを全体として検査する。違反が確定した案を除き、一案だけが残れば全保存条件を再実行する。複数案が残れば、選択が残っている組の候補だけを返す。判定に必要な証明を確認できなければ、作業版を確定せず診断を返す。

通常の型・参照、呼び出し方針、公開 API 移行の検査も確定前に行う。新しい失敗例、曖昧な候補、異常終了などでは元の検証診断と修復できなかった理由を返す。`draft:keep` で保留した場合は、呼び出し側が適用した編集と検査設定が `draft:resume` に引き継がれる。修復案の検査や保存に失敗した場合は、再開時に修復候補を改めて検証する。Git のコミットや追加の SPG ファイルは不要。 [二回帰を含む検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/HISTORY_RECOVERY.md#故障を-git-に保存する前に直す)

`verify` に `{"reference":"passing.spg.json"}` を渡すと、現在の検証結果と、参照版から復元した候補の試験結果を一度に取得できる。参照版は呼び出し側が選ぶ。現在の版を一度実行し、同じ失敗例を使って上記の候補を調べる。一意に通る場合、`snapshot_repair` に候補数・試験数・ID、`verified_candidate_requirements` に候補で合格した実行条件、`suggested_call` に基準リビジョンと `verify:true` を持つ `apply` を返す。この応答中の `function_checks` は現在の版の観測値。提示した置換は具体的なノード値を保持し、適用時点に再び全条件を検査する。基準リビジョンが進んだ場合は拒否する。照会後に参照ファイルが変更されても置換の意味は変わらない。候補が一意に決まらない場合や参照が無効な場合は、通常の検証結果に `snapshot_diagnostics` を添える。照会でプロジェクトを更新することはない。

MCP の `verify`、シェルの `mizume call <project> verify`、JSON Lines の `{"op":"verify"}` は、同じ保存条件と承認済みの証明を検査する。JSON Lines でも `summary:true`、`strict:true`、`reuse:true` を指定できる。厳密検証の失敗は、シェルでは終了コード、JSON Lines では該当行の `ok:false`、MCP ではツールエラーで示す。証明だけがある場合の `native_checks` は0で、証明の結果は別のフィールドで返す。

`summary:true` を加えると、現在版の全結果の代わりに実行・失敗・構造・手動の各条件数と最大 4 件の診断を返す。失敗した関数例の診断には要求 ID と期待値・実測値が付く。参照版を併用したときも修復候補と `suggested_call` を返す。

`apply` と `deliver` の `"diagnostics":"summary"` は、実行例の失敗が 5 件以上ある場合に応答を要約する。全条件を検査したうえで、失敗例を最大 4 件表示し、先頭の診断に `native_failure_summary` を付ける。`total_examples` と `shown_examples` は失敗例の全数と表示数。`groups` は先頭から最大 8 組の件数と要求 ID を返し、残りの組数を `omitted_groups` に返す。関数例は関数・C 公開境界・実行状態、実行ファイルの例は実行状態でまとめ、別の組から優先して例を取る。修復不能の理由など、実行例以外の診断も返す。すべての失敗例を見るにはこの指定を省くか `"diagnostics":"full"` を指定する。保留した作業版を再開する場合も、表示方法は呼び出しごとに指定できる。

### 同じセッションで検証結果を再利用する

MCP とシェルの `verify`、JSON Lines の `{"op":"verify","reuse":true}`、MCP とシェルの `apply` の `verify:true` と `reuse:true` では、直近の検証で得たネイティブ実行の観測を使える。関数例では要求ノードと、対象関数・依存の差し替え・推移的な呼び出し先を比較し、構造が同一で正常終了した観測を再利用する。

差し替えを使わない直接の関数例では、同じ保持契約で分岐することを両版で検査し、その入力で選ぶ委譲先と推移的な依存が同一で副作用がなければ、反対側の変更後も観測を再利用する。この判定では、両版の関数がどの枝からも外部 C を呼ばないことを確認する。実行環境が外部 C に依存する例と、C 公開シンボルを経由する例は再実行する。同じ SPG にある他の関数の外部依存は、分離した直接試験の観測に影響しない。

実行ファイルでは、入口の読み取り上限も含め、生成する LLVM IR とリンクするファイル用ランタイムが同じ場合に限る。外部 C をリンクする実行ファイルは再実行する。入口から到達しない関数やレコード型の変更では、これらが変わらなければ再実行を省ける。引数と初期ファイルが共通の条件ごとに、すべての要求ノードと先の合格結果を照合し、新規・変更・不合格の条件が一つでもあればその入力は再実行する。`reused_function_checks` と `reused_executable_checks` はそれぞれ再実行を省いた要求数。構造・型・参照は毎回検証する。

再利用は処理系の同じセッションの直近の一版に限る。セッションを開き直す場合や、`reuse` を省略する場合は改めて実行する。同じセッションでもバックエンドの実行環境を変更した場合は、再利用を省いて検証する。修復・統合操作と `deliver` は各操作が発行する版をネイティブ実行で検証する。 [CLI の測定](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/HISTOGRAM_BENCHMARK.md#変更のない実行条件を再利用する)

同じ接続で `verify` に記録された全入力の証明でも、承認コミット、旧関数または述語、現在の公開関数とその推移的な依存が同じ場合は合格を再利用する。モジュールを指定した条件では、承認された各公開関数が引き続き同じモジュールから公開されていることを確認する。 `reused_result_equivalence_checks` と `reused_postcondition_checks` は再利用した判定数で、0 件なら省略する。全件表示では対応する判定に `reused:true` が付く。相違、判断不能、未検証の条件は改めて証明する。 `deliver`、修復、Git の統合と履歴復旧では接続内の証明記録を引き継がない。

変更した共通の呼び出し先について、純粋な計算として全入力の結果が等しいと直接証明できれば、その箇所を同じ依存として扱い、利用側の証明を再利用できる。候補は4箇所以上から呼ばれる関数で、同値性と事後条件の検査でそれぞれ最大2関数を追加比較する。同値性を確立できない場合は利用側を通常どおり検査する。

### 承認したソルバーの結果を別のプロセスに引き継ぐ

管理された環境で `MIZUME_Z3` に Z3 の絶対パスを設定し、`mizume record-proofs project.spg.json` の成功時の標準出力を保管する。同値性と事後条件を最初から照合し、合格したときだけ、ソルバーが反例なしと判定した SMT 照会の SHA-256 を記録する。記録は最大16,384照会。具体的な入力でのネイティブ試験や発行の承認は別に実施する。

後続の検証、確定、発行、統合で利用するときは、承認担当が `MIZUME_APPROVED_PROOF_RECEIPT` に記録ファイルの絶対パスを、`MIZUME_APPROVED_PROOF_RECEIPT_SHA256` に承認したファイルの SHA-256 を設定する。両方の設定と記録を候補の作成過程から独立して管理する。SHA-256 は承認したファイルを指し、記録に書かれた証明結果の根拠は先の検証環境にある。承認した記録の改変、処理系や Z3 の実行ファイルの差し替えには `invalid_proof_receipt` を返す。

Kernel は構造・型・参照と承認条件を通常どおり照合し、判定式全体と探索方式の指定が一致する場合にソルバーの起動を省く。記録にない式は通常どおり検証する。具体的な入力のネイティブ試験や発行先の検査にはこの記録を使わない。CLI の `call` と MCP では再利用した場合に、省いた起動数 `reused_solver_checks` と記録の `approved_proof_receipt_sha256` を返す。別プロセスを対象にするこの指定と、同じ接続内で検証を引き継ぐ `reuse:true` は独立して使える。 [発行・改変・反例の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/review/test_result_proofs.py)

### 発行に使う承認を環境で固定する

発行専用のプロセスで `MIZUME_RELEASE_POLICY` に JSON ファイルのパスを指定する。設定は `format:1`、`artifact`（`executable`、`dylib`、`static_archive`）と、承認条件またはファイル畳み込みの資源上限を少なくとも一つ持つ。承認条件は `preserve_from`、`plan_from`、`native_probe`、空でない `native_headers`。旧版と計画の承認は完全な Git コミット ID で指定する。同じファイルに `baseline_evidence`、`allow_toolchain_change`、`revise_requirements` または `revise_requirements_for` も設定できる。ファイルは16 KiBまで。

`deliver` が承認や成果物の種別を省略したときは設定から補う。指定した値が設定と異なると `release_policy_conflict` を返す。承認した改訂が設定に含まれる場合、同じ改訂だけを実施できる。応答には適用したファイルの `release_policy_sha256` が入る。通常発行・事前検証・候補選択は、検証を終え、SPG を確定する前に同じ設定ファイルのハッシュを照合する。異なれば `release_policy_changed` を返して確定と発行を中止する。正式発行と保持していた候補の発行では、成果物の SHA-256 を照合した後、出力を配置する直前にも確認する。その時点で設定が変わっていれば、確定済みの SPG を保持し、`artifact.status:"failed"` と `release_policy_changed` を返す。開始時に設定ファイルの読込み・構文・承認指定が失敗した場合は `invalid_release_policy` を返す。

統合試験では、正しい実行ファイルを作りながら新しい例を一件削除する候補を用意した。方針を設定した発行では要求を引き継ぎ、エージェントが承認引数を送らなくても削除をコンパイル前に拒否する。例を保持した候補は同じ条件で発行できた。別工程を持つ Rust・C++ でも、同じ固定承認を使えば省略を検出できる。 [既存方式を含む発行条件の校正](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/LZ4_COMPATIBILITY.md#提出された版を変更せずに発行する)・[固定承認の統合試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_plan.py)

#### 配布先に合わせて畳み込みのバッファ上限を固定する

実行ファイルの `deliver` に `max_fold_buffer_bytes`（1〜8,388,608）を追加すると、その成果物で到達する各 `fold_file` と `fold_line_pair` の上限は、ノード上の `max_buffer_bytes` と指定値の小さい方になる。発行担当は同じ値を `MIZUME_RELEASE_POLICY` に指定できる。既存の SPG から配布先ごとに異なる上限で発行でき、`edits:[]` ならリビジョンは進まない。

```json
{"format":1,"artifact":"executable","max_fold_buffer_bytes":32768}
```

応答の `max_fold_buffer_bytes` は発行に使った上限。発行環境で固定した場合は、事前検証の SHA-256 が設定と成果物に結び付く。上限を変更したときは再度事前検証する。保存条件と必要な旧版の観測は、上限を適用した同じ候補で検査する。対象は `fold_file` と `fold_line_pair` の入力バッファ。 [ネイティブ実測](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FILE_FOLD_SCHEDULE.md#配布先の上限で同じ確定版を発行する)

#### 証明できたファイル更新の参照表を生成する

実行ファイルの `deliver` または発行設定に `fold_lookup_budget_bytes` を指定する。生成した表を LLVM へ渡す際の合計バイト数の上限で、入力バッファ用の上限とは独立する。未指定、または表一枚分の1,028バイト未満の場合は元の更新を使う。

```json
{"format":1,"artifact":"executable","max_fold_buffer_bytes":32768,"fold_lookup_budget_bytes":1028}
```

`fold_file` の更新式に `(i32, i32) → i32` の関数呼び出しがあり、その第二引数に現在のバイトを直接渡す場合、Kernel が元の更新を観測して表を作る。すべての初期状態と0〜255のバイトについて Z3 で同値と確認できた呼び出しだけを差し替える。同じ更新が複数の対象呼び出しに使われる場合は一枚の表を共有する。通常の呼び出しは元の関数を使い、SPG は変わらない。

応答の `fold_lookup` に予算、使用した表のバイト数、証明できた更新数、置き換えた呼び出し数を返す。同値性が成立しない、証明が不明、ソルバーが利用できないなどの場合は元の更新を使い、`skipped` に理由ごとの件数を返す。発行時の保存例と必要な旧版の観測は、選んだ方式を含む同じ候補で検査する。発行設定に固定した場合は、表の有無を含む成果物と設定を事前検証のハッシュで照合する。 [導出と計測](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FILE_FOLD_SCHEDULE.md#元の更新関数から別の更新を導出する)

#### 証明できたファイル更新を並列処理する

実行ファイルの `deliver` または発行設定に `fold_parallel_lanes`（1〜4）を指定する。これは呼び出し元を含め、一つの畳み込みで同時に処理できる区間数の上限。未指定または1ならワーカーを追加しない。1〜4を指定した場合、短いバイト履歴から妥当性と観測値が決まると証明できる更新は、同じ走査の中で複数バイトをまとめて処理できる。2以上で、状態とバイトをこの順に直接渡す `(i32, i32) → i32` の更新を対象に、元の順序で合成できる規則を導く。`i32` のレコードは、各フィールドの独立した更新を証明できる場合か、状態全体とバイトを受け取る関数がレコード全体の剰余アフィン変換だと証明できる場合に扱う。`bool` が1〜2個あり、ほかのフィールドが `i32` のレコードでは、真偽値の遷移と各計数値の増分が現在の計数値に依存しないことを証明できる場合に扱う。表の生成も指定した場合は証明済みの表を併用できる。 [結合規則の証明](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FILE_FOLD_SCHEDULE.md#更新式だけから区間の結合を導く)

初期値がリテラルのレコードでは、従来の結合を使えない場合にも、有限の制御状態と各整数の更新を SPG から調べる。本体が空でリテラルのレコードを直接返す初期化関数も扱う。次の整数を元の整数一つと定数の加算、または定数で表せるとき、入力の順に合成する区間要約を生成する。制御状態に含められるのは真偽値と、到達する値を有限に閉じられる整数一つ。この解析は外部ソルバーを使わず、到達状態、分類したバイト、生成する表の大きさを制限する。 [位置を引き継ぐファイル走査](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FILE_FOLD_SCHEDULE.md#状態の位置を引き継ぐ並列走査)

```json
{"format":1,"artifact":"executable","max_fold_buffer_bytes":1048576,"fold_lookup_budget_bytes":1028,"fold_parallel_lanes":4}
```

実行時は一度の読み取りで保持した区間を共有する。256 KiB 以上の区間が二つ取れる場合だけ並列処理し、スレッドを開始できない区間は呼び出し元が処理する。条件に合わない更新、結合の証明が得られない場合、小さい入力バッファでは順次処理を使う。入力バッファの上限と読み取ったバイト数の計上はそのまま適用する。スレッドや結合用の補助領域は入力バッファとは別に使う。

応答の `fold_parallel` に `max_lanes`、加算の `additive_folds`、ビット線形の `linear_folds`、該当する場合はスカラーの剰余アフィン変換を使う `affine_folds` を返す。レコードは独立した複数の結合を使う `record_folds`、全体を一つのアフィン変換として結合する `coupled_folds`、真偽値の状態を引き継ぐ `finite_folds` に数える。そのうち先頭1バイトで状態が一致し、後続の計算を共有できる畳み込みは `reset_mode_folds` にも数える。元の整数を選んで引き継ぐ結合は `copy_folds` に数える。そのうち短い履歴からの走査を生成できた件数は `local_scans` に返す。適用できない畳み込みについては `skipped` に理由と件数を返す。結合規則が使えることを示す情報で、実際の入力でスレッドが稼働した数は実行時に決まる。発行設定で固定すると、同じ候補で保存例と必要な旧版の観測を検査し、成果物と設定を事前検証のハッシュで照合する。

#### 承認した依存とヘッダー一式を固定する

発行担当は `native_headers` に、対象ターゲット用のアーカイブと、それに対応するヘッダー一式を固定できる。

```json
{"format":1,"artifact":"dylib","native_headers":[{"archive":12,
  "sha256":"0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
  "commit":"0123456789abcdef0123456789abcdef01234567",
  "header":"include/dependency.h","files":["include/dependency.h","include/types.h"]}]}
```

承認は16件まで。各項目は `native_archive` の ID、現在のネイティブターゲットで許可する SHA-256、完全な Git コミット ID、入口の `.h`、入口を含む1〜64件の付随ファイルを指定する。依存の同じ ID に複数のハッシュを承認できる。候補が固定するハッシュに対応するヘッダーと戻り値の条件を使う。同じ ID とハッシュの組は1件に限る。パスは SPG のディレクトリからの相対パス。指定コミットの通常ファイルを、各依存につき合計8 MiBまで、同じ相対配置で一時ディレクトリに復元する。Clang にはその配置とホストの標準ヘッダーを使い、`CPATH` と `C_INCLUDE_PATH` による追加探索を外す。

設定がある場合、候補のすべての C インポートと C 資源は承認した共有依存を参照する。未承認の参照は `unapproved_native_import`、対象ターゲットのハッシュが承認と異なれば `unapproved_native_archive`、Git に承認ファイルがなければ `invalid_native_header_approval` となる。Kernel は発行する候補の C 宣言をビルド前に照合し、確定済みの提出を `edits:[]` で発行する場合も同じ条件を適用する。成功応答の `native_headers` に、検査した依存 ID `archive` と `checked_import_symbols` が入る。アーカイブとヘッダーの組み合わせの承認は発行担当が行い、発行時に実際のアーカイブと保存した振る舞いも検査する。 [共同で使う二つのヘッダーを固定した発行](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/ZSTD_RESOURCES.md#承認した依存を確定後の発行に適用する)

#### 公開入口が返す外部 API の結果を指定する

共有ライブラリを発行する場合、`native_headers` の各依存に `"return_from":[{"export":"decode_counts","import":"uncompress2_z"}]` を指定できる。公開 C シンボルと外部 C インポートのシンボルを名前で指定する。各依存につき32件まで。公開シンボルは承認全体で一意とする。候補の公開入口が正常に返る場合、その値が指定した承認済みアーカイブのインポートに由来することをコンパイル前に検査する。共有ライブラリ向けの規則を実行ファイルの発行に指定した場合は `invalid_release_policy` となる。

Kernel は関数の戻り式を辿り、内部関数への呼び出し、レコードのフィールド取得、ローカル変数を経由できる。同じブロックの直列の初期化・代入は実行順に追跡する。分岐やループで書き換わり得る変数の出所は未確認に戻し、その後の無条件の代入から追跡を再開する。指定した公開入口が見つからなければ `missing_approved_c_export`、結果の出所を確認できなければ `unproven_native_export_result` を返す。他の入口での呼び出しや、後で上書きされた値だけでは条件を満たさない。成功時は `native_headers` の各項目に `checked_export_results` が入る。引数や出力バイトが正しいことは、保存した要求とネイティブ試験で確認する。 [zlib の発行試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/ZLIB_COUNTS.md#新版-api-の利用を公開入口ごとに保持する)

#### 既存のネイティブ試験を発行条件にする

信頼する発行環境の設定に `native_probe:{"executable":"/absolute/path/to/check","sha256":"…"}` を加えると、`deliver` は保存条件と互換条件を満たした候補を、承認した検査用実行ファイルへ渡す。検査用実行ファイルは、第一引数で候補の絶対パスを受け取り、合格時に終了コード0を返す。候補と検査用実行ファイルは一時領域にコピーする。検査用実行ファイルは、コピー後の位置でも起動できるように用意する。

承認ファイルと実行ファイルを発行担当が管理する。検査の開始前に承認したハッシュを照合し、終了コードまたは期限で不合格となった場合は、確定版と発行先を保持する。候補のコピーを検査が変更した場合も確定を拒否する。試験の期限は `MIZUME_NATIVE_TIMEOUT_MS` を使い、既定は2秒。macOS と Linux では期限を超えた検査のプロセスグループを停止する。発行に成功すると、`native_probe` に検査用実行ファイルと実際に発行した成果物の SHA-256 を返す。 [結果とファイルの検査](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_probe.py)

`native_probe` に `metrics:true` を指定すると、第2引数に計測値の出力ファイルのパスを渡す。`{"runtime_ratio":1.2,"maximum_ratio":3}` のように、名前と有限の数値の組を1〜16件、4 KiB以内の JSON で書く。名前は1〜48文字の ASCII 英数字とアンダースコア。成功時は `native_probe.metrics`、有効な計測値を伴う不合格時は `release_probe_metrics` で返す。終了状態と設定した観測条件を確認する。正常終了時に有効な計測値がない場合は `invalid_release_probe_metrics` で止まる。 [計測値と実行ログの試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_probe_metrics.py)

#### C 資源を使う公開入口にネイティブ検査を適用する

共有ライブラリの発行方針で `preserve_from` を指定し、`native_probe` に `"c_exports_using":{"resource":17,"abi_from":24}` を加えられる。 `resource` は承認版の `c_resource`、`abi_from` はその資源を使う承認版の C 公開入口の ID。検査用実行ファイルには候補ライブラリに続いて、検査する C シンボルを一行に一つずつ列挙したファイルの絶対パスが渡る。 `metrics:true` のときは、従来どおり第2引数が計測値の出力先となり、シンボル一覧は第3引数になる。

Kernel は確定候補の構造依存と関数呼び出しをたどり、直接または間接に資源を使う公開入口を選ぶ。承認版で同じ資源を使っていた入口も含めるので、候補から資源への参照を削除しても対象に残る。資源のタグ、取得と解放のシンボル、アーカイブへの結び付けは承認版と一致させる。対象の入口が欠ける場合や、引数・戻り値・公開引数の配置が承認した ABI と一致しない場合は、候補をコンパイルする前に `invalid_release_probe_coverage` で発行を止める。

成功時は `native_probe.checked_c_exports` に検査へ渡したシンボルを返す。発行担当は、対象の入口に共通の振る舞いを確認する検査用実行ファイルを承認する。どの入口で回復や永続化が成功したかは検査用実行ファイルで確認する。構造依存の探索は SPG に現れる範囲を対象とする。外部コードが独自に開始する処理や、共通の検査では扱えない公開 ABI は、発行時に別途確認が必要になる。 [SQLite での検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/C_HEADER_BINDINGS.md#資源を使う新しい公開入口にも保存結果の検査を適用する)

資源を介さない C 呼び出しから入口を選ぶ場合は `"c_exports_using":{"import":17,"abi_from":24}` を使う。 `import` は承認版の `c_import` の ID で、候補でも同じ宣言を参照する。共有依存のアーカイブのハッシュは既存の規則に従って更新できる。

公開するモジュール全体を選ぶ場合は `"c_exports_using":{"module":17,"abi_from":24}` を使う。承認版と候補の両方で、指定モジュールの関数を公開する C 入口を列挙する。新しい入口が以前の外部依存を使わない場合でも検査に含む。承認版の入口と ABI を維持し、同じ観測器で呼び出せる公開 ABI を使う。別のモジュールの入口には、その公開境界に合った発行条件を設定する。選択には `resource`、`import`、`module` のいずれか一つを指定する。 [SQLx の発行試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SQLX_STREAM_TERMINATION.md#モジュールの新しい公開入口を検査に加える)

#### 共通の結果列から公開 API の検査を導出する

`native_probe.events` に、処理をすべて観測した場合の期待値 `cases` と、各公開 API で見える結果を表す `views` を設定できる。たとえば、行を一つ返したあとで失敗する処理を次のように指定する。

```json
{
  "cases": {
    "conflict": [
      {"kind": "value", "channel": "row", "value": 7},
      {"kind": "error", "code": "conflict"},
      {"kind": "end"}
    ]
  },
  "views": {
    "fetch_rows": {"mode": "stream", "channel": "row"},
    "fetch_all": {"mode": "collect", "channel": "row"},
    "fetch_first": {"mode": "first", "channel": "row"}
  }
}
```

`value` は符号付き64ビット整数。ケース、ビュー、値のチャネル、エラーコードの名前は1〜48文字の ASCII 英数字とアンダースコアを使う。ケースとビューは一つ以上必要。承認する結果列は `end` で一度終了し、`error` がある場合はその直後に終了する。

| モード | 選んだチャネルから期待する結果 |
| --- | --- |
| `stream` | 対象の値、エラー、終了を元の順番で返す |
| `collect` | 成功時は対象の値の列を返す。失敗時はエラーを一つ返す |
| `first` | 対象の最初の値か、それより前のエラーを一つ返す。どちらも無い場合は空の列を返す |

`channel` を省略するとすべての値が対象になる。上の例では、`fetch_rows` は値・エラー・終了、`fetch_all` はエラー、`fetch_first` は値を観測する。

検査用実行ファイルへ入力を渡す場合、各ケースを `{"input":{"needle":7,"strict":true},"trace":[{"kind":"end"}]}` の形にする。`input` は名前から符号付き64ビット整数、真偽値、文字列への対応。キーにはケース名と同じ規則を使う。同じ契約の全ケースをこの形式にそろえる。結果列だけを指定する既存の形式も使える。

入力付きの契約では、Kernel がケース名と `input` の対応だけを一時 JSON ファイルに書き、その絶対パスを検査の最後の引数として渡す。検査用実行ファイルはこの入力を候補に適用して観測を返す。期待値の照合は Kernel が行い、終了後に入力ファイルの内容や種類が変わっていれば `release_probe_inputs_changed` で止める。

承認済みの検査用実行ファイルには、従来の引数に続けて観測ファイルの絶対パスが渡る。候補を観測し、ビュー名からケース名、その観測結果の配列へ対応する JSON を書く。上の例では、`{"fetch_rows":{"conflict":[…]},"fetch_all":{"conflict":[…]},"fetch_first":{"conflict":[…]}}` の形になる。全ビューと全ケースを含め、観測ファイルは通常512 KiB以内とする。Kernel が期待値を導出して観測と照合し、合格時は `native_probe.checked_event_cases` に検査した組数を返す。不一致の場合は `release_probe_event_mismatch` が、最初の差を `release_probe_events` の `view`、`case`、0始まりの `index`、`expected`、`actual` で返す。結果がその位置まで無い場合は `null`。観測が欠けるか形式が不正なら `invalid_release_probe_events` となる。

入力付きのケースでは、`state:{"after_all":[1,3,4],"after_first":[1,3]}` のように、実行後の状態を名前付きの整数列で登録できる。状態を検査するビューの `state` にグループ名を指定し、全ケースにそのグループを用意する。観測器はそのビューの各ケースを `{"trace":[…],"state":[1,3,4]}` で報告する。引数の入力ファイルに期待する状態は含まれない。Kernel は結果列を投影して照合し、状態列も順序と値を照合する。状態が不一致なら `release_probe_event_mismatch` の `release_probe_events` に状態グループ名 `state` と、異なる位置の整数または `null` を返す。要求された状態の観測自体が欠けていれば `invalid_release_probe_events` となる。`state` を指定しないビューは結果列を照合する。観測器が同じ報告に状態も含めることはできる。 [SQLx の保存行の検査](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SQLX_STREAM_TERMINATION.md#入力と保存結果を一緒に引き継ぐ)

ビューの対応付けと、候補から結果を測る手順は発行担当が承認する。Kernel が導出するのは指定したケースとビューでの期待値。全入力や、外部状態の変化を検査する場合は、それに対応する観測も用意する。 [SQLx を含む発行試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SQLX_STREAM_TERMINATION.md#共通の結果列を発行条件として使う)

`events.follow_exports:true` を指定すると、`views` のキーは `c_exports_using` が選ぶ C シンボルに対応する。Kernel は、選ばれた全入口に発行前の検査を要求する。登録済みの入口と同じ関数を公開する別名や、引数を同じ順番で渡し結果をそのまま返す関数は、同じ C 結果の対応付けを持ち、適用できる承認済みビューが一意なら、そのビューを引き継ぐ。間に純粋な局所の別名や委譲関数があっても追跡する。 新しい入口で製品の振る舞いを変える場合は、発行担当が `views` または `set_views` でその契約を先に指定する。構造上の同じ委譲関係では、変更後に求める振る舞いまで判断できない。 [cJSON の事例](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/CJSON_SORT_POLICY.md#追加時と後続の発行で検査する)

継承先が決まらない場合は、コンパイル前に `missing_release_probe_view` が対象の入口を示す。候補側での依存の削除と、承認済みの入口を削除せずに別実装へ差し替える変更でも、承認版で選んだ入口は検査に残る。検査用実行ファイルは、第1引数の候補と `c-exports.txt` にある全シンボルを使って観測を作る。新しい入口に合わせた観測用実行ファイルの再ビルドは、同じ ABI を名前で処理できる場合に省ける。成功時の `native_probe.inherited_event_views` は、新しいシンボルと引き継いだ既存ビューを返す。資源・インポートを指定した場合は、現在か承認版のどちらかでその依存へ到達する入口を選ぶ。モジュールを指定した場合は、その所属から検査対象を選ぶ。選択内の新しい公開入口に継承先が無ければ、明示したビューで検査する。 [SQLx の公開入口追加の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SQLX_STREAM_TERMINATION.md#公開入口の追加に検査を引き継ぐ)

#### 発行時に既存の結果列とビューを維持する

発行担当が、承認版の SPG と同じディレクトリに16 KiB以内の JSON を Git で保存する。内容は承認済みの `{"events":{…},"c_exports_using":{…}}`。ここでの `events` はビュー、明示ケース、使用する場合は生成結果のハッシュを含む完全な定義で、入口の選択を使わない契約では `c_exports_using` を省ける。後続の発行方針では同じコミットの `preserve_from` を指定し、`native_probe.events` に `{"baseline":{"file":"approved-events.json"}}` を設定すると、そのコミットに保存したケース・ビューと `follow_exports` の設定を使う。発行方針の `c_exports_using` は承認版の指定と同じにする。

新しいケースは `events.add_cases`、追加・変更する明示ビューは `events.set_views` に該当分だけ設定する。`add_cases` で承認済みのケース名を再利用すると、値が同じでも拒否する。継承元が変わる場合も、既存ビューの意味を変えるには `baseline.revise_views` に該当する公開入口を記載する。たとえば `{"baseline":{"file":"approved-events.json","revise_views":["fetch_v2"]},"set_views":{"fetch_v2":{"mode":"collect","channel":"row"}}}` で一入口の取得方法を改訂できる。従来の完全な `cases`・`views` と `baseline` を併記する設定も使える。

入力を持つ承認済みケースに状態検査を足すには、`events.add_states` に `{"insert":{"saved":[1,3,4]}}` の形でケース名と追加する状態グループを指定する。追加したグループはビューの `state` で参照し、そのビューが検査する全ケースに用意する。既存グループの値とケースの入力・結果列は承認版からそのまま使う。同じ値でも既存グループは `add_states` で指定できない。宣言済みのビューに追加する場合は `set_views` と `baseline.revise_views` で明示する。指定する改訂範囲には、継承で検査内容が変わる入口も含める。

承認済みの状態だけを変えるには、発行担当が `events.revise_states` にケース名、状態グループ名、新しい値を指定する。たとえば `{"baseline":{"file":"approved-events.json"},"revise_states":{"insert":{"saved":[1,3,4]}}}` で、`insert` の既存の `saved` を改訂する。入力・結果列と、指定外のケース・グループには既存の条件を使う。同じグループを見るすべてのビューに改訂を適用し、継承ビューも候補で実行する。改訂には、旧版に存在して検査されていたグループ、変更された値、新版でもそのグループを検査するビューが必要。ビュー自体の変更は従来どおり `baseline.revise_views` で承認する。合格時の `native_probe.revised_event_states` は改訂したケース名からグループ名の配列への対応。 [fmt の二段階の改訂](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FMT_STATE_REVISIONS.md)

既存ケースの入力・結果列を維持し、状態とビューには承認済みの改訂を適用する。追加ケースも承認版と同じ入力形式にそろえる。ビューも追加できる。承認済みの入口の選択条件を維持し、入口の自動選択とビューの継承を有効にしていた場合はその設定も維持する。ビューは継承を解決したうえでモード、チャネル、状態グループを比較する。`revise_views` には両版にある実際の変更だけを名前で列挙する。省略時は改訂を承認しない。指定外の改訂、既存ビューの削除、承認のない期待値の変更、余分な承認名は `release_probe_contract_changed` で拒否する。承認ファイルを読めない場合、内容が不正な場合、入口の選択条件が異なる場合は `invalid_release_probe_baseline` となる。改訂を承認しても候補を実行して全組を検査する。合格時の `native_probe.revised_event_views` に改訂したビュー名が入る。

依存の削除やモジュール間の移動で選択から外れた承認済みの公開入口には、初回の発行でもビューを明記する。明記がなければ `missing_release_probe_view` で拒否する。次の承認版にも明記したビューを保存すると、同じ入口の検査が続く。

発行方針の `native_probe.export_event_contract:true` を指定すると、発行に成功した応答の `native_probe.event_contract` から、次の承認版へ保存する JSON を取得できる。含まれるのは検査に使った条件を保存する `events`、設定している場合の `c_exports_using`、確定した SPG の `graph_sha256`。候補の観測値は期待値へ取り込まない。明示ビューを保存し、継承ビューは次回も SPG から導出する。旧版への参照と今回限りの改訂指定は保存しない。事前検証や不成立の発行では返さない。16 KiBの承認ファイルに収まらなければ `invalid_release_event_contract_export` で発行を止める。

発行担当は `event_contract` を空白を省いた JSON で保存し、対応する SPG と同じ Git コミットで承認する。ハッシュ付きの条件を別のグラフと組み合わせると、次回 `invalid_release_probe_baseline` で拒否する。 [SQLx の改訂試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SQLX_STREAM_TERMINATION.md#一つの入口だけの振る舞いの改訂を承認する)

#### 承認した規則から結果列を生成する

発行環境で `native_probe.case_generator:{"executable":"/absolute/path/to/generator","sha256":"<実行ファイルの SHA-256>"}` を設定し、`events.generated_cases_sha256` に生成結果の SHA-256 を指定できる。新規の契約では `cases` と併用でき、生成したケースだけを使うなら `cases` を省略できる。既存の承認に初めて追加する場合は `events.add_generated_cases_sha256` を `baseline` とともに指定する。実行ファイルと生成結果のハッシュはいずれも64桁の小文字16進数。

発行前に、Kernel は発行環境が指定した生成器を一時領域にコピーしてハッシュを照合し、出力先の絶対パス一つを渡して実行する。生成器には候補成果物のパスを渡さない。生成器は通常の `cases` と同じ形式の JSON オブジェクトを、32 MiB 以内の通常ファイルに書く。出力は空白も含むバイト列のハッシュで照合する。初回承認時は発行担当が同じ生成器で出力を確認してハッシュを記録する。

生成したケースの名前は手書きのケースと重複できない。従来の結果列・入力形式・状態グループの検査を、両方を合わせた集合に適用する。観測器には従来どおり入力だけを渡す。生成ケースを使う契約の観測ファイルの上限は32 MiB。生成結果が承認値と異なる場合は `release_probe_generated_cases_changed`、構造やケースの組み合わせが不正な場合は `invalid_release_probe_generated_cases`。生成器の承認が欠ける場合、実行ファイルのハッシュが異なる場合、実行が正常終了しない場合、出力が所定のファイルでない場合は `invalid_release_probe_case_generator` で発行を止める。

`export_event_contract` の承認ファイルは、明示したケースと生成結果のハッシュを保存する。通常の後続発行では承認済みハッシュを維持し、同じ結果を再生する。既存の `add_cases` と `revise_states` は明示ケースに使える。 [SQLite の発行試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SQLITE_PREPARE_SCOPE.md#承認したケースを生成して引き継ぐ)

生成結果の更新には、新しいハッシュを `events.replace_generated_cases_sha256` に指定し、`native_probe.previous_case_generator` で旧承認の結果を再生する実行ファイルを指定する。旧生成器の形式も `case_generator` と同じ。両生成器のファイルのハッシュと、各生成結果のハッシュを照合して比較する。既存のケース名・入力・結果列を保持したまま、新しい名前のケースを追加できる。

既存ケースの状態を改訂する場合は、`events.baseline.revise_generated_states:{"nan":["padded"]}` のように、変更を承認するケース名と状態グループを指定する。指定した状態は両版で検査され、実際に変更されている必要がある。ケースの削除や入力・結果列の変更、承認外の状態差、余分な改訂指定は `release_probe_contract_changed`。候補は新しい条件の全ケースで検査し、成功時は `revised_event_states` に変更した状態を返す。次の承認ファイルには新しいハッシュを保存する。 [fmt の公開版による比較](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FMT_STATE_REVISIONS.md#生成した条件に同じ改訂を適用する)

#### 旧期待値に規則を適用して改訂を承認する

改訂するケースと新しい状態を旧期待値から導く場合は、`native_probe.revision_generator` に生成器の絶対パスと SHA-256 を指定し、`events.baseline.generated_revision_sha256` にその出力の SHA-256 を指定する。`replace_generated_cases_sha256` と旧・新版のケース生成器を使う更新で利用できる。この方式では `revise_generated_states` のケース名列挙を省く。

Kernel は先に旧ケース生成器の出力を旧承認のハッシュと照合する。改訂の生成器には第1引数で出力先、第2引数でその旧ケースを置いた JSON ファイルの絶対パスを渡す。新しい期待値や候補バイナリのパスは渡さない。改訂の出力は `{"case":{"state_group":[1,2]}}` の形式で、32 MiB 以内の通常ファイル。事前承認した出力とバイト単位で照合する。

Kernel は旧・新版で観測される変更済みの状態に限って、改訂の出力と新版の期待値が一致することを要求する。ここで指定された範囲以外では以前の入力・結果列・状態を維持する。成功時の `native_probe.generated_revised_states_count` は承認して照合したケースと状態グループの組数。指定した全ケースの実行検査も行い、次の承認には新版のケース生成結果のハッシュを保持する。 [fmt の広域発行試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FMT_STATE_REVISIONS.md#広域試験を発行条件にする)

#### 分割を変更できる連続範囲を検査する

発行方針に `preserve_from` と `native_probe.partitions_from:"wav-contract.json"` を指定する。承認版の SPG と同じディレクトリに、次の形式の JSON を Git で登録する。Kernel は承認コミットのファイルを読み、現在の発行方針はファイル名だけを指定する。承認ファイルの上限は16 KiB。

```json
{
  "format": 1,
  "views": ["frame", "packet"],
  "cases": {"wav": {"start": 0, "end": 5001, "ticks_per_second": 48000}}
}
```

ビューとケースの名前は1〜48文字の ASCII 英数字かアンダースコアで、各集合に一つ以上の異なる名前を指定する。ケースごとに符号付き64ビット整数の半開区間 `[start, end)` と、正の符号なし32ビット整数の `ticks_per_second` を指定する。同じケースをすべてのビューで検査する。

計測値、C シンボル一覧、結果列を使う場合は、その後の最後の引数で観測出力先を渡す。検査用実行ファイルは、`{"frame":{"wav":[…]},"packet":{"wav":[…]}}` の形で、全ビューの全ケースを512 KiB以内の JSON に書く。各配列要素は `{"start":0,"ticks":4096,"microseconds":85333}` の形。`start` は符号付き64ビット整数、`ticks` は正の符号なし64ビット整数、`microseconds` は符号なし64ビット整数。

観測順の隣り合う区間に隙間や重複がなく、承認した範囲を覆うことを検査する。空区間には空の配列が対応する。各区間の秒数はティック数と承認した単位から求め、整数マイクロ秒への丸めで生じる半マイクロ秒までの差を許す。区間の件数や切れ目は変えられる。

不一致は `release_probe_partition_mismatch` が `release_probe_partitions` にビュー、ケース、0始まりの位置、理由、次に期待した開始位置、承認済みの終点と単位、該当する観測を返す。理由には `discontinuity`（隙間または重複）、`past_end`（範囲外）、`duration`（秒数の不一致）、`incomplete`（末尾までの観測が不足）がある。観測が欠ける場合、その位置の `actual` は `null`。承認コミットの指定漏れやディレクトリを含むパスは `invalid_release_policy`。不正な承認ファイルと観測ファイルは、それぞれ `invalid_release_probe_partition_contract`、`invalid_release_probe_partitions` で止める。成功時は `native_probe.partitions` に検査組数 `checked_cases` と承認ファイルの `contract_sha256` を返す。 [FFmpeg の発行検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FFPROBE_DURATION.md#一つの承認条件を後続の発行に適用する)

元の JSON レコードを渡す場合は、承認ファイルに `record_projection` を加える。

```json
{
  "records": "packets_and_frames",
  "view": "type",
  "equals": {"stream_index": 0},
  "fields": {
    "frame": {
      "start": ["pts"],
      "ticks": ["duration", "pkt_duration"],
      "seconds": ["duration_time", "pkt_duration_time"]
    },
    "packet": {
      "start": ["pts"],
      "ticks": ["duration"],
      "seconds": ["duration_time"]
    }
  }
}
```

観測器は `{"wav":{"packets_and_frames":[…]}}` のように、承認済みのケース名から JSON オブジェクトへの対応を書き出す。Kernel は `records` の配列だけを読み、各レコードの `view` で承認済みのビューを選ぶ。任意の `equals` はレコード内の指定フィールドを符号付き64ビット整数と照合する。`fields` は承認済みビューすべてに対応し、各役割に一つ以上の名前を指定する。指定する名前は1〜48文字の ASCII 英数字かアンダースコア。レコード内で参照する名前は、ビューごとに異なる役割で共有できない。

`start` と `ticks` は元の JSON 整数を使う。`seconds` は非負の十進秒の文字列で、小数部は付ける場合に1〜6桁。整数マイクロ秒に正確に変換する。各役割で承認した名前のいずれかが必要で、同時に現れた別名は変換後の値がすべて一致する必要がある。ケース名、各ケースの最上位オブジェクト、選択したレコードのキーの重複や、承認外のビュー、別名の不一致は `invalid_release_probe_partitions` で発行を止める。選択に使わない属性は照合の対象外。 [公開名をビューごとに承認する試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FFPROBE_DURATION.md#観測器から公開名への依存を取り除く)

#### 承認済みの例を異なる順番で実行する

発行環境を `{"format":1,"artifact":"dylib","preserve_from":"<承認済み Git コミットの完全 ID>","history_independent":[42]}` と設定すると、`deliver` は指定した C 公開入口の結果が直前の呼び出しから独立しているかを検査する。`history_independent` には承認版の C 公開入口 ID を最大8件指定できる。候補側も同じ ID、C シンボル、ABI を持つ必要がある。各入口に直接付いた、置換実行指定のない保持例を使う。入口ごとに異なる入力が2件以上必要で、全入口の順序付きペアは合計128件まで。上限を超えると `history_pair_limit`、入力が不足すると `insufficient_history_examples` となる。

同じ入口の入力を全順序で二つずつ組み合わせる。同じ入力の連続呼び出しも含める。各ペアの二つは同じプロセスで、ペアごとに新しいプロセスで実行する。どちらの結果も承認版の期待値と照合し、出力バッファの期待も検査する。入力が同じ保持例は一回の呼び出しにまとめ、各保持例の期待値を検査する。成功応答の `history_independent` は入口 `export`、入力数 `inputs`、実行した `pairs` を返す。失敗時の `native_history_failed` は `history_pair` に承認版の二つの保持例 ID を返す。通常の単発検査も実行する。

この設定は呼び出しごとの結果が独立する公開入口向け。指定した例の長さ2の系列を検査する。複数の入口をまたぐ状態共有や、状態を段階的に引き継ぐ処理には、別途対応する系列の検査が必要になる。 [TurboJPEG の発行試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/TURBOJPEG_MODE_STATE.md#承認した例を並べ替えて回帰を拒否する)

### 確定前に発行候補を比較する

`deliver` に `dry_run:true` を指定すると、一時領域で候補をビルドし、通常の発行と同じ承認・互換条件・ネイティブ試験を実行する。合格の `artifact.status` は `verified`。この候補と発行済み成果物には、検証に使ったバイト列の `artifact.sha256` が付く。Kernel は検証後と発行直前に一時成果物を照合する。応答の `revision` は確定版、`candidate_revision` は候補に割り当てた版を示す。候補の比較は同じ基準版から行え、発行時は選んだ編集を通常の `deliver` に送る。 [同じ発行条件で候補を比較する試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_preflight.py)

発行環境で `MIZUME_RELEASE_POLICY` を設定している場合、合格した試行は `preflight_sha256` と `artifact.sha256` を返す。正式発行で `expected_preflight_sha256` に前者を指定すると、基準と候補の SPG、発行方針ファイル、プロジェクト内の出力名、ビルドした成果物の内容が試行時と一致することを要求する。いずれかが変わった場合は確定前に `release_preflight_changed` を返す。`expected_preflight_sha256` は `dry_run:true` と併用できない。承認は発行担当が管理し、ハッシュは試行した候補と正式発行の一致を確かめるために使う。正式発行では通常の検証を実行し、発行直前に成果物のハッシュも再照合する。出力名を含める前に取得したハッシュを使う場合は、現行の処理系で事前検証を行う。 [一致と不一致を確かめる試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_preflight.py)

識別子追跡のある候補に新しいノードが残る場合、事前検証は `preflight_allocation_nonce` も返す。正式発行では `expected_preflight_sha256` とともに同名の引数として渡す。Kernel は乱数、基準版と候補を使って割当元を再現し、確定する SPG のハッシュを事前検証に照合する。独立に行った事前検証は別の乱数を使う。値の省略は `release_preflight_allocation_required`、別の値や別の候補では `release_preflight_changed` を返し、確定と発行を止める。 [別プロセスから確定する回帰試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_preflight.py)

ハッシュを作るときも、開いたセッションの基準版と保存済みの SPG を照合する。この時点で版が異なる場合は `release_preflight_changed` となる。

畳み込みの任意の最適化には Z3 の処理量制限と2秒のプロセス上限を適用する。事前検証と正式発行で証明の成否が異なり、成果物も変わった場合はハッシュの照合で拒否する。 [再検証中にソルバーを停止した対照](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FILE_FOLD_SCHEDULE.md#発行の再検証で同じ最適化を選ぶ)

#### 同じ接続で保持した候補を発行する

ホストが発行方針を指定した MCP 接続で、`dry_run:true` と `retain_preflight:true` を指定すると、合格した候補とネイティブ成果物を一件保持する。応答の `retained_preflight:true` を確認したら、発行する候補のハッシュだけを同じ接続の `deliver` に送る。

```json
{"publish_preflight_sha256":"<事前検証の preflight_sha256>"}
```

Kernel は保持したリビジョン、保存済み SPG、発行方針、出力先、成果物の SHA-256 を照合し、事前検証で指定した名前で発行する。検証済み候補を使うため、編集、割当の再指定、再ビルド、保存例の再実行を省ける。保持を指定した別の候補が合格すると差し替わる。同じバイナリでも出力名が変われば承認ハッシュが変わり、取り替え前のハッシュは `preflight_not_retained` を返す。接続を閉じると候補を破棄する。

SPG の確定後に出力先が競合したり、配置直前に発行方針の不一致が分かったりした場合は `artifact.status:"failed"` と `artifact.retry_retained_publication:true` を返す。出力先と発行方針の条件がそろったら、同じ接続で元の `publish_preflight_sha256` を送る。Kernel は確定後の SPG、承認方針、成果物のハッシュを照合し、同じ成果物の配置を再試行する。SPG の確定は一度だけ行う。配置に成功するまで、確定版の `native_probe.event_contract` や `baseline_evidence` は返さない。

ホストが完全な Git コミット ID で基準版と受け入れ計画を固定した場合は、`preserve_from` と `plan_from` の検証結果も保持できる。事前検証でその場で証明した同値条件と事後条件も引き継ぐ。

承認した静的アーカイブを使う場合は、発行方針に `retain_native_preflight:true` と `native_headers` を設定する。候補の外部 C 宣言を承認済みヘッダーと照合し、候補と基準版をそれぞれの確定したアーカイブで検証する。承認後はこの成果物と事前検証時の観測を使うため、アーカイブの配布元が利用できなくなっても発行できる。ホストがこの設定を選ぶ場合は、検証から発行までに変わり得る実行環境の条件を発行工程で扱う。承認済み観測ファイル、`history_independent`、外部から読み込んだ承認済み証明記録を使う発行は通常の経路で検証する。 [静的アーカイブの発行試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_archive.py)

ホストが `native_probe.retain_preflight:true` を指定すると、事前検証の外部プローブの結果も保持する。承認ではプローブを再実行せず、検査時と同じバイナリを発行する。この設定は、検査時点の観測を承認する場合に使う。発行直前の環境や外部システムを確かめる試験では通常の再検証を使う。事前検証の応答には確認結果を返し、次版で承認に使う `native_probe.event_contract` は発行成功時に返す。[外部プローブの発行試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_probe_events.py)

macOS arm64 で、独立関数1万件のうち200件を編集し、前後各5回を計測した。承認の要求本文は12,382→95バイト、承認後の応答までの中央値は267.0→21.7 msだった。発行した実行ファイル、保存済み SPG と発行応答は一致した。保存版を同じリビジョンの別内容に置き換えた場合、方針と一時成果物を変えた場合、既存の出力先がある場合はそれぞれ拒否した。コンパイラを使えない状態では再ビルド経路が失敗し、保持した候補は検証済みバイナリで発行できた。 [測定](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/retained-preflight/results.json)・[再現コード](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/retained_preflight.py)

別の二コミットに固定した基準版と計画を使う計測では、基準の旧例1件を実行し、計画の2条件に合格した。独立関数1万件のうち200件と入口の式を編集し、計画の追加条件を1件保存する操作を、前後各5回比較した。事前検証の中央値は664→654 ms、承認後は672→24 ms、承認の要求本文は12,730→95バイトだった。応答と成果物と確定版は一致した。Git を呼び出せなくした対照では、再検証する経路は失敗し、保持した候補は事前検証の記録とバイナリで発行できた。計画の不足、基準版の外部ネイティブ宣言、事前検証後の方針変更は拒否した。数字はこの発行操作の範囲。 [各試行](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/retained-preflight/pinned.json)・[対照試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_preflight.py)

同じ規模の共有ライブラリでは、C 公開関数の承認済みの例と計画を検査した。各5回で事前検証の中央値は1,431→1,419 ms、承認後は1,469→24 ms、承認の要求本文は12,771→95バイトだった。バイナリと SPG、C の戻り値と観測記録を照合した。観測に記録された処理系のハッシュは実際に使った各バイナリと照合した。 [共有ライブラリの測定](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/retained-preflight/dylib.json)

PNG の Paeth 予測では、確定済みの出力条件と実行例を計画に含め、両方式を5回ずつ比較した。事前検証の中央値は2,379→2,398 ms、承認後は2,433→11 ms。承認時の Z3 起動は2→0回で、出力名の絶対パス以外の応答、確定版、成果物は一致した。libpng の4,096入力と独立した C 判定器の16,777,216入力に両方式が合格した。事前検証後にソルバーを使えなくした場合、保持した候補だけが発行できた。同点規則に不具合がある候補、および外部承認済みの証明記録を利用する候補の保持は拒否した。 [証明を含む発行の測定](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/retained-preflight/proofs.json)

Codex CLI 0.171.0-alpha.13.2 と `gpt-6.2-sol` の互換試験では、モデルが事前検証とハッシュによる発行を各1回呼び、確定版と実行結果を独立に照合できた。1件の疎通試験であり、モデル費用の比較は別の課題で行う。 [Codex の記録](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/retained-preflight/codex.json)

計測時の事前検証ハッシュを再現する組は、基準版 `374011c` と変更版 `e67fcdb`。現行の処理系で測り直す場合は、最初の引数にも同じ現行バイナリを渡し、編集を再送する経路と保持した候補を使う経路を比較する。

当時の再現コードを参照する。 [retained_preflight](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/retained_preflight.py)

Git で固定した条件の計測は、基準版に `42b4457` を使用し、上のコマンドに `--pinned` を加える。共有ライブラリには基準版 `a40480d` と `--pinned --artifact dylib` を使う。

Paeth の計測は、基準版 `937573c` と変更版をビルドし、libpng の開発環境と `MIZUME_Z3` を用意して [retained_proofs](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/retained_proofs.py)（当時の引数 `/path/to/baseline/mizume /path/to/mizume`） を実行する。

#### 一回の要求で選択して発行する

発行担当が承認した `native_probe` が結果列や区間を検査する場合、`deliver` の `selection` で2〜8候補を比較し、契約を満たす候補が一つなら発行する。ホストの発行方針で `plan_from` を固定した場合は、その計画の保存条件でも一意の候補を選べる。各候補の編集は、確定版に共通の `edits` を適用した作業版から始まる。編集には `insert`、`replace`、`remove`、`set_entry`、`set_requirement_retained` を使える。共通分と個別分を合わせて、候補ごとに256件まで。候補名は一意とし、計測値の名前とともに1〜48文字の ASCII 英数字またはアンダースコアを使う。

生成したケースと改訂結果は、同じ承認版を使う一回の候補選択の中で再利用する。候補ごとに生成器の実行ファイルのハッシュ、公開入口、ABI、継承するビューを確認し、候補のバイナリを実行して全条件を照合する。再利用の範囲は一回の要求内。 [fmt の候補選択での測定](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FMT_STATE_REVISIONS.md#一回の候補選択で承認データを再利用する)

```json
{"revision":4,"output":"encoder.dylib",
 "edits":[{"op":"replace","id":20,"node":{"kind":"i32","value":2}}],
 "selection":{"candidates":[
   {"name":"reuse","edits":[{"op":"replace","id":27,"node":{"kind":"i32","value":0}}]},
   {"name":"split","edits":[{"op":"replace","id":27,"node":{"kind":"i32","value":1}}]}]}}
```

承認済みの検査が計測値を返す場合は、`selection.metric` に項目名を渡して合格候補の単独首位を選べる。小さい値を選ぶ既定の `min` から変更するには、`selection.direction:"max"` を指定する。負荷や計測のばらつきは、承認した検査側で扱う。

各候補に通常の発行条件を適用する。同値条件や事後条件を破る反例が確認できた場合と、最後まで実行できた保存例の結果が期待と異なる場合は、その候補を比較から除く。検査用実行ファイルが正常終了して観測がそろい、契約違反を確認した場合も同様。数値で比較するときは、検査用実行ファイルが失敗の終了コードと指定した計測値を返した候補も比較から除く。除外した候補の `diagnostics` には確認できた違反を返す。承認計画の条件が改訂されている場合、証明が未確定の場合、観測の欠落や形式不良、選んだ計測値の欠落、構造や型の検証エラー、異常終了、期限切れがある場合は、選択を中止して確定・発行を保留する。

合格候補がなければ `release_selection_rejected` となる。承認済みの観測で複数が合格した場合と、数値による比較で首位が同点の場合は `release_selection_tied` となる。応答の `release_selection` には各候補の判定、選択した名前、計測値で選んだ場合の項目と値が入る。承認ファイルと確定版、候補のハッシュを発行直前に照合し、検証した候補のバイナリを使う。`expected_preflight_sha256` は候補選択には使えない。 [選択と発行の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_selection.py)・[cJSON の三版の比較](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/CJSON_SORT_POLICY.md#承認から発行版を一回の要求で選ぶ)

ホストがプローブで `retain_preflight:true` を許可した場合は、`selection` と `dry_run:true`、`retain_preflight:true` を一緒に送ると、比較した結果と選択された候補を同じ接続で保持する。ハッシュは確定前の候補と成果物に加え、選択に渡した引数と比較結果にも結び付く。発行担当は `release_selection` を確認し、`publish_preflight_sha256` だけを送って発行する。検査と比較は繰り返さない。

`receipt:"summary"` を指定すると、通常発行と同じように、確認した保存例・全入力の同値条件・事後条件の ID をそれぞれ件数で返す。候補を保持した場合は、発行時にも事前検証で選んだ応答の粒度を使う。

### 承認した戻り値の互換性を発行条件にする

対応する純粋な計算を両版からビットベクトル式へ変換し、関数定義と公開入出力の対応が同じ式になる場合は、その場で全入力の同値性を確定する。式が異なるときは通常のソルバー検証を行う。レコードの配置と論理フィールドの対応も双方で確認する。対応外の処理や変換上限に達した場合は引き続き未確認となる。 [初回検証の比較](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SCALAR_COMPATIBILITY.md#両版で同じ式を生成する場合の初回検証)

公開 SPG 関数の戻り値を全入力で維持する方針は、保持要求に `preserve_result_from` を加えて保存できる。戻り値全体を対象とする場合は、承認したローカル Git コミットの完全な ID を文字列で指定する。同じパスの SPG を読み、両版の同じ公開関数を対応付ける。`targets` には、`i32`、`bool`、`size` またはそれらのフィールドを持つレコードを入出力に使う公開関数一つか、モジュール一つを指定する。モジュールを指定すると、承認した版でそのモジュールが公開していたすべての関数を照合する。公開関数が一つ以上必要で、承認した関数が引き続き同じモジュールから公開されていなければ判断不能とする。承認後に追加した公開関数は、次に基準を承認するまで対象に入らない。解析範囲は `review` と共通。 [全入力比較の条件](AGENT_INTEGRATION.md#変更範囲と検証状況を確認する)

```json
{"kind":"requirement","retained":true,"statement":"承認した版と同じ添字を返す","targets":[52],"preserve_result_from":"0123456789abcdef0123456789abcdef01234567"}
```

公開関数がレコードを返す場合は、比較するフィールドの安定 ID を指定できる。たとえば項目61の既存の値を全入力で維持したまま、同じレコードの別の項目を意図的に改訂できる。この条件は一つの公開関数と、その戻り値に属する一つのフィールドを対象にする。判定と反例に `field` が入り、反例ではその項目の値を両版のネイティブ関数で照合する。既存のスカラー・レコードの純粋な計算、および一つの `byte_view` を使う有限の走査を検査できる。走査の場合は `i32` と `bool` の項目を正確に導ける範囲で判定する。

```json
{"kind":"requirement","retained":true,"statement":"同じ入力を受理する","targets":[52],"preserve_result_from":{"commit":"0123456789abcdef0123456789abcdef01234567","field":61}}
```

`verify` は `result_equivalence` に要求 ID、比較先、判定を返す。モジュールを指定した条件では、モジュールと比較した関数の ID も返す。`summary:true` の場合は `result_equivalence_summary` に関数ごとの同値、相違、判断不能の件数と、同値以外の先頭 4 件を返す。基準版のモジュールから対象を取得できない場合は、条件について一件の判断不能を返す。CI では `verify` の `strict:true` を使うと、保存例の失敗、同値性の不合格・判断不能、未確定の構造条件をエラーとして返す。少なくとも一件の保存例または保持した同値性が必要になる。`apply` の `verify:true` と `deliver` は条件を再実行し、相違や判断不能があれば確定を拒否する。モジュールを照合中に見つけた最初の拒否理由で打ち切る。成功時の `verified_result_equivalence` は条件の ID。`receipt:"summary"` では `verified_result_equivalence_count` を返す。発行ではこの条件に加え、成果物の種類に対応するネイティブ試験にも合格する必要がある。

`deliver` は確定済みの作業版にあるこの条件を、同じ発行操作で外したり、別の参照やフィールドへ付け替えたりする編集を拒否する。承認済みの過去の発行版の条件も守るには、完全なそのコミットを `preserve_from` に指定する。意図した仕様改訂では、変更後の要求を含む `plan_from` と [改訂対象の指定](AGENT_INTEGRATION.md#検証した成果物を発行する)を使う。比較対象として指定した関数またはモジュールと条件の種類を保ち、新しく承認した参照に候補が合うことを確認して発行する。モジュールの基準を改訂すると、新たに承認した版の公開範囲を使う。

両版の公開関数が `(状態型, byte_view) -> 状態型` で、初期値から状態を更新しながら入力を先頭から1バイトずつ読み、最後の状態を返す場合も `preserve_result_from` の対象にできる。Kernel は両版の走査と状態更新の構造を確認する。状態型には `i32`、`bool`、`size`、対応するレコードを使える。状態更新は同じ型の状態と1バイトを表す `i32` を受け取り、同じ型を返す純粋な関数。すべての状態と0から255までの値の一致を検証する。一致すれば任意長の入力で同じ結果になる。更新の差は1バイトの反例として両版で実行する。走査でバッファーを変更する処理や、対象外の更新を含む場合は確定できない。 [CRC32C での全長の検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SCALAR_COMPATIBILITY.md#crc32c-のバイト走査を全長で比較する)

状態に続いて複数の `byte_view` を受け取り、一つの走査の結果を次の入力の走査へ渡す公開関数にも使える。引数は状態を含め16個までで、各ビューを最大一度走査する形が対象。途中の結果に名前を付けることもできる。走査の順序が同じ版では順に全長の一致を検査する。省略または順序変更があれば、1バイトを含むビューを使って反例の有無を調べ、反例がなければ未確認を返す。 [分割した入力の検査](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SCALAR_COMPATIBILITY.md#別々のビューを走査する公開入口を守る)

公開関数がリテラルで初期化したレコードを `byte_view` の1バイトずつで更新する形でも使える。結果には、走査後のレコード、そのフィールド、または走査後のレコードを引数とする純粋な関数を指定する。その関数は `i32`、`bool`、またはそれらのフィールドからなる公開レコードを返せる。初期値と走査を共有関数に置き、`implement_delegation` で公開関数を作っても検査できる。委譲先は SPG のモジュールから公開する。C API への公開は別に指定できる。

Kernel は初期値から到達する状態を調べ、その状態とバイトが決まったとき、公開する値に関係する整数の更新がアフィン変換で表せるかを検査する。対象は最大16フィールドの `i32`・`bool` の状態。最大3つの真偽値と、必要なら一つの整数フィールドを有限の状態として扱い、最大64状態まで探索する。結果は、有限の状態で決まる真偽値、または整数フィールドのアフィン式として比較する。32ビットの折り返しも含む。同じ公開関数・基準版の複数の結果フィールドは、有限状態の解析を共有できる。まとめて同値と確認できない場合は個々の条件を検査し、反例は影響を受けるフィールドに結び付ける。

この方法で単一の件数や真偽値を扱えない場合は、最大3つの `bool` を持つ状態を対象に、従来のソルバーによる検査を使える。この場合は、真偽値の更新と対象整数の増分がどの整数フィールドの現在値にも依存せず、結果が一つの整数と終端補正か、真偽値で決まることを検査する。得られた状態と更新は同じ比較処理に渡す。どちらの方法でも、違いを示すバイト列を両版で実行して結果を照合する。対応する構造の外にある場合や探索の上限に達した場合は、承認済みの同値性を未確認として扱う。 [実行例と発行の検査](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SCALAR_COMPATIBILITY.md#内部状態を変えて公開する件数を保つ)

### 受理範囲の改訂で既存の結果を引き継ぐ

公開関数が受理を表す真偽値をレコードで返すとき、保持要求に `preserve_result_from` の `domain` を設定できる。スカラーまたはレコードを引数とする純粋な計算と、有限状態として解析できる公開バイトレポートを対象にする。

```json
{"kind":"requirement","retained":true,"statement":"旧版が受理した入力とその結果を保つ","targets":[52],"preserve_result_from":{"commit":"0123456789abcdef0123456789abcdef01234567","domain":{"direction":"extend","accept":61}}}
```

`extend` は旧版が受理した全入力について、候補も受理し、観測値が一致することを確かめる。`restrict` は候補が受理する全入力を同じ方法で確認する。`accept` は両版で同じ公開 `bool` フィールド。観測値は既定で承認版の全フィールドを使う。`fields` に作業版のフィールド ID を並べると観測値を指定でき、空の配列なら受理の方向だけを検査する。

候補の受理範囲を特定の文法に限定するときは、その文法を記録した承認版から `accept` のフィールド同値性も保持する。発行前の照会では `review` の `section:"equivalence"` に `target` と `domain` を与え、対応する方向と観測値を照合できる。ネイティブ実行で確認した反例は `domain_compatibility` に表示する。スカラー・レコードの計算には既存のビットベクトル検査を使う。バイトレポートは有限状態とアフィンな観測値に解析できなければ未確認になる。

### 承認した出力条件を確定に使う

`postcondition` を保持要求に保存すると、指定した版の条件を、対象関数の全入力について検査する。`targets` は公開 SPG 関数一つ。`postcondition.commit` は同じ SPG を保持する承認済み Git コミットの完全な ID。`predicate` はそのコミットで公開されていた条件関数の ID。条件関数は対象と同じ引数に対象の戻り値を加えて受け取り、`bool` を返す。入出力にはスカラーと対応するレコードを使い、演算はその範囲の同値性検査と共通。

```json
{"kind":"requirement","retained":true,"statement":"承認した範囲内の結果を返す","targets":[52],"postcondition":{"commit":"0123456789abcdef0123456789abcdef01234567","predicate":61}}
```

検証付きの `apply`、`deliver`、Git の構造統合、履歴修復の確定前にも検査する。`verify` の `postconditions` は条件ごとの判定、`postconditions_summary` は成立・違反・判断不能の件数と先頭の例を返す。`strict:true` は違反と判断不能をエラーとして返す。成功した確定操作では `verified_postconditions` が要求 ID を返し、短い受領結果では `verified_postconditions_count` を返す。違反の診断 `postcondition_failed` には、両関数で確認した反例が入る。

発行時の条件の取り外しや付け替えは拒否する。条件を意図して改訂する場合は `plan_from` と [改訂対象の指定](AGENT_INTEGRATION.md#検証した成果物を発行する)を使い、明示した承認版の条件が成立することを検査する。 [出力条件の検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/RESULT_POSTCONDITIONS.md)

### 互換性を維持する入力の範囲を組み立てる

`derive_compatibility_predicate` に公開関数、同じ引数を取る真偽値関数、生成する条件名を指定する。指定の真偽値関数が偽になる全入力について、同じ版の公開関数と結果が一致することを求める条件を、その関数と同じモジュールに作る。両関数は外部作用を持たず、戻り値の比較は `i32` または `i32` のフィールドからなるレコードに対応する。

```json
{"op":"derive_compatibility_predicate","function":52,"except_when":60,"name":"keep_existing_color_index"}
```

`apply` の `inserted` に入る条件 ID を確認し、例外の範囲と比較元を含むコミットを承認してから、その ID とコミットを保持要求の `postcondition` に記録する。例外内で新たに必要な挙動は、独立した条件や例として記録できる。証明の対象にできる実装の範囲は通常の事後条件と共通。 [QOI の例外を発行する試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/RESULT_POSTCONDITIONS.md#承認した入力だけで結果の変更を許す)

### 承認済みのフィールド対応を復旧する

`restore_result_fields` は `apply` または `deliver` の単独編集として実行する。`requirement` は保持した戻り値の同値性条件、`reference_commit` はレコードへの移行後に承認した完全な Git コミット ID。現行版と復旧元には同じ系統の追跡付き ID と同じ保持条件が必要になる。条件が指定する元の振る舞いは `preserve_result_from` が決める。復旧元のコミットからはフィールド対応を取得する。

```json
{"revision":8,"edits":[{"op":"restore_result_fields","requirement":52,"reference_commit":"0123456789abcdef0123456789abcdef01234567"}]}
```

Kernel は承認した出力との差をネイティブ実行で確認できた関数から、復旧元と同じ呼び出し、呼び出し先、引数位置のレコードを探す。 対応するバイト走査では、同じ更新の呼び出しと実装が続いている場合に、その更新が直接返すレコードも調べる。同じ型と値式の ID を持つレコードのうち、フィールドとの対応だけが変わった箇所を対象にする。関数に候補が一つなら値式と評価順を保って対応を戻す。ある関数に候補が複数あるか、全体に候補がない場合は `no_unique_result_repair` に判断材料を返す。修復した関数を間接的に使っていた公開関数も、修復後に合格することを確かめる。

確定前に、保持した同値性と保存済みのネイティブ条件を検査する。いずれかの確認に失敗すると確定済みの SPG は維持される。成功時は `result_field_repair` に復旧元と対象関数・レコードの件数を返す。復旧元の選定や意図した仕様の改訂は、承認手順に従う。

### 承認済みの旧実行結果を引き継ぐ

実行環境を管理する側は、新規の `verify` に `export_baseline_evidence:true` を指定して、`baseline_evidence` の内容を SPG と同じディレクトリの JSON ファイルに保存できる。対象は合格した保持例のうち、純粋な公開関数を直接呼び、出力バッファと依存の差し替えを使わない例。1件から65,536件までを記録する。外部挙動や現行版の発行結果は別に検証する。

記録と SPG を同じ Git コミットに入れ、管理者が承認した**完全なコミット ID**、JSON ファイル名、`compare_baseline:true` を `prior_examples` または `prior_summary` の `review` に渡す。読み取るのは指定コミット内の通常ファイル。記録を使う側でも SPG、Mizume 実行ファイル、Clang の版表示、実行ターゲットを照合する。観測を作った環境と承認者への信頼は、コミットを選ぶ側が担う。 `reuse:true` はそれぞれ別の実行方法で指定する。

```json
{"base_commit":"0123456789abcdef0123456789abcdef01234567","section":"prior_summary",
 "example_scope":"affected","compare_baseline":true,"baseline_evidence":"verified-baseline.json"}
```

利用できた旧例の数を `baseline_evidence.used`、個別例を `baseline_recorded:true` で示す。その例で双方の関数とすべての依存が一致すると `baseline_shared:true` が付き、一方でも異なれば候補を実行する。有効な記録に含まれない例は通常どおり比較する。`deliver` は承認された基準と候補をネイティブで検査する。 [観測の検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/review/test_review_evidence.py)

C 公開入口の結果を引き継ぐ場合、承認側で `verify` に `export_library_evidence:true` を指定する。処理系が検証用の共有ライブラリを組み立て、その同じファイルの SHA-256 と合格した保持例の ID を `baseline_evidence.library` に返す。対象は結果を照合し、出力バッファがある場合はすべてに期待するバイト列を指定した C 公開入口。C が更新する長さをレコードで受ける場合は、例で指定したレコードのフィールドと出力バイトを記録する。旧例を候補に適用する際の長さの対応は C の引数位置で決まり、内部フィールドの並び順とは独立している。旧版に固定した外部アーカイブが後の環境で使えない場合も、その検証時点の結果を比較に引用できる。 `review` は旧例に `baseline_recorded:true`、記録全体に `baseline_evidence.library_sha256` を返し、候補の C 入口を実行する。最新環境で旧版を再現できるかの確認には、記録を使わない通常の比較を使用する。発行する実ファイルは `deliver` で検証する。

発行したライブラリの記録が必要な場合は、`deliver` に `export_library_evidence:true` を指定する。発行方針がライブラリの種別を固定していれば `artifact` を省略できる。要求で種別を指定する場合は `dylib` または `static_archive` を使う。発行に成功した応答に、実ファイルの SHA-256 と、発行後に保存されたリビジョンの SPG に対する `baseline_evidence` が含まれる。対象となる保持例がそろわなければ確定前に失敗する。承認側は SPG と記録を同じコミットに保存し、配布ファイルを別の場所から取得した際は `library.sha256` と照合する。

発行時に旧観測を適用するには、`deliver` の `preserve_from` に承認済みコミットの完全な ID、`baseline_evidence` にそのコミットに保存した JSON ファイル名を指定する。発行条件は旧観測に含まれる例を引用し、候補として発行するライブラリで条件を照合する。承認版の ABI、構造条件、追加の発行計画は通常どおり検査する。使用した記録と件数は `preservation.baseline_evidence` に入り、今回の発行物の新しい記録を出力する場合は `export_library_evidence:true` を併用できる。

旧例で C 公開入口が返したレコードに値の差がある場合、`review` の `prior_examples`・`prior_summary`・`preservation` と発行拒否の `release_preservation.items` は `c_output_differences` を返す。`lengths` は差のある長さを C の引数順に最大4件表示する。`argument` は公開 C 宣言の0始まりの引数位置、`parameter` は Mizume 関数の0始まりの引数位置。`field` は候補がその位置に使うフィールド ID、`expected` は旧例がその位置に要求する値、`actual` は候補の実測値。C の戻り値にも差があれば、同じ三項目を `returned` に返す。出力バイトだけに差がある場合は既存の `observation.outputs` を参照する。

C 公開宣言の差が同じ結果レコードの長さの割り当てに限られ、旧例の回帰をその割り当てだけで説明できる場合、発行拒否の `release_preservation.checks.c_output_slot_edits`、または `review` の `preservation.c_output_slot_edits` に最大4件の `replace` 編集を返す。変更対象ごとに、候補の実測値を承認版の引数位置に戻した場合の結果を、既に合格したものも含めて選択済みの旧例すべてと照合する。出力バイトの違い、未確認の旧例、承認された例外がある場合は候補を返さない。再試行では、候補の算出に使った同じリビジョンと編集列にこの編集を追加し、同じ承認情報を指定した `deliver` で発行物を再検証する。診断を返した操作では編集を適用しない。

処理系を更新した場合は、同じネイティブターゲットで得た旧記録を `allow_toolchain_change:true` で明示的に使える。既定では、処理系または Clang の照合情報が異なる記録を拒否する。更新を許した場合も、承認した SPG、記録の形式、ネイティブターゲットを検査し、照会または発行が選んだ旧例を新版で実行する。純粋関数でも処理系が異なる場合は旧観測を新版の結果に流用しない。記録を用いた応答に `toolchain_changed:true` が付く。

### Git 履歴から参照版を選んで回帰を直す

MCP またはシェルで `recover {}` を呼ぶと、Kernel が現在の確定リビジョンを基準にする。呼び出し側が既に基準を決めている場合は `revision` を指定できる。修復を実行するには、現在の SPG が同じパスの Git HEAD で追跡される通常ファイルと一致する必要がある。

保持された公開関数の保存例が失敗した場合は HEAD の第一親を最大 32 コミット、異なる SPG を最大 8 版調べる。対象パスが消えた地点、逆行したリビジョン、廃止した ID の再利用、失敗例が改訂された境界、実行が異常終了した版で探索を中止する。各 Git スナップショットは 16 MiB 以内。失敗例のうち少なくとも一つを引き継ぎ、その版の保存済み実行条件がすべて通った最も近い祖先を参照版にする。新しく加わった条件も含めて、現行版の全保存条件を通る一意の復元を求める。独立した複数故障についても、上記の候補探索と全体検証を通った場合だけ確定する。標準の `recover` は確定直前の修復と同じ探索を使い、単独・二箇所の復元と独立した組の合格案を、承認済みの同値性・事後条件で区別する。未解決の組に `retain_example` で追加された例も保存済みの証明と一緒に検証し、確定前にすべての証明を再検査する。候補が複数、探索上限超過、または適用不能なら理由を返し、作業版を破棄する。

履歴からの復元では、成功応答に確定済みの `revision`、`anchor_commit`、`reference_commit`、`inspected_snapshots`、上記と同じ `snapshot_repair` と `verified_requirements` が含まれる。保持した証明を検証した場合は `verified_result_equivalence` または `verified_postconditions` に要求 ID が入る。C 宣言の参照先だけを元に戻した場合は、ABI を保った `restored_c_binding` に `declaration`、`symbol`、`previous_function`、`restored_function` を返す。これらの検証結果は返された確定リビジョンに対応する。参照の選択根拠はローカル Git の履歴、安定 ID、保存条件。配布元や任意のコミットの出自を別途認証する仕組みはこの操作の範囲外。同じ作業ディレクトリのチェックアウトと編集はほかの Kernel 操作と同様に同期して行う。未記録の SPG や異なるパスの明示的な参照には従来の修復操作を使える。

既定の `recover` では、実行条件が合格していても、単一の保持済みの直接的な `preserve_result_from` に反例がある場合、その参照コミットから修復できる。同じ関数 ID の内部を比較し、以前の演算子またはスカラーリテラルに一箇所だけ戻す候補を最大8件調べる。二項演算のオペランドとそれ以外の変更を維持する。全入力で承認版と同値になる局所候補が一つだけなら、`restored_expression` に要求・関数・式の ID と候補数を返す。局所候補がすべて除外された場合はアフィン式の再構築を試み、成功時は `restored_affine_body` を返す。直接の証明が複数失敗する場合、区別できない局所候補がある場合、または対応範囲での復旧が成立しない場合は確定を保留する。

直接の同値条件が合格する場合は、追跡 ID のある承認版を参照するモジュール条件からも復旧できます。公開関数で反例を確認したら、現行版と承認版の両方から、その関数が呼ぶ計算を辿ります。同じ関数が所有する差分から、演算子またはスカラーリテラルを一つ戻す候補を最大8件検査します。修復箇所の関数自体に直接の条件を置く必要はありません。候補が一意で、影響する公開関数と実行入口がすべて保持済みモジュール条件の承認範囲に含まれ、影響する呼び出し経路がすべて純粋な場合に進みます。複数のモジュールに波及する場合は、モジュールごとに参照する承認版で公開範囲を確認します。承認後に公開した入口も、その入口に対する承認が必要です。成功時の `restored_expression.function` は修復した関数、`public_function` は反例を起点にした公開関数です。

複数のモジュール条件で回帰を直す場合は、`repair_independent:true` を指定できる。保持例と直接の同値条件が開始時に合格している場合に限り、モジュール条件ごとに一意な演算子・リテラル修復を探す。修復先から呼び出し元に向かって辿った関数集合が重ならない場合は、まとめて検証し、一つのトランザクションで確定する。共有の呼び出し元がある場合はスナップショットを保って `overlapping_expression_recovery` を返す。成功時は `restored_expressions` に各修復と参照コミットが入る。

確定前に残るすべての実行条件と証明を確認する。保存例・証明のどちらから復旧した場合も、確定直前に保存済み SPG と Git HEAD の変化を検査する。変化を検出した場合は確定を拒否する。共有関数の修復で依存モジュールの証明も通れば一度に確定できる。他の関数に独立した故障が残れば確定を拒否する。成功応答は `revision`、`anchor_commit`、`reference_commit`、選んだ修復、`verified_requirements` と確認した証明の要求 ID を含む。 [PNG の局所復旧](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/RESULT_POSTCONDITIONS.md#保存例を通る故障を同じ関数内で復旧する)・[SQLite の式の再構築](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/AFFINE_SYNTHESIS.md#保存例を通る回帰から復旧する)

独立した複数の故障を個別に調べられる場合は、解が複数残った組の診断をまとめて返す。同じ `repair_group` を持つ候補は、同じ組で選ぶ選択肢。過去または現在の保存入力を参照できる場合は `retain_example` に `reference_commit` と `examples`（2〜4 件）を指定し、すべての回答を一度に渡せる。入力の参照先は承認前の確定版または選んだ過去版。候補と新しい例をまとめて検証し、全条件を通る一意の復元と確定した例の ID を `snapshot_repair.retained_examples` に返す。一部の組しか決まらなければ確定せず、残った組を返す。単数の場合は `example` と `retained_example` を使う。 [二つの公開関数での検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/HISTORY_RECOVERY.md#独立した複数の質問を一度に解く)

複数の組をまたぐ保存済みの証明がある場合、Kernel はすべての証明を通る組み合わせを求める。その組み合わせを区別できる実行例がそろう場合は、一意に決めるために必要な最少の組だけを返す。区別例が足りない場合は、残る組をすべて返す。明示または保存済みの参照版維持方針がある履歴修復では、その方針を適用できるようにすべての未解決の組を内部で調べる。回答後は、追加した例と保存済みの証明で全体を再検証する。

要求者が「保存例で決まらない箇所は過去の挙動を維持する」と指定した場合は、要求文を `preserve_reference` に渡せる。Kernel は通常の保存条件で候補を絞り、解が複数のときだけ、見つけた区別入力に対する参照版の戻り値を使う。旧版で実行でき、各組で同じ結果を返す候補が一つに決まれば、その入力・観測値・要求文を保存し、全条件を検証して確定する。契約によって一意になった修復は、すでに保存した条件で確定する。

```json
{"revision":12,"preserve_reference":"現在の保存条件で決まらない入力では、以前の戻り値を維持する"}
```

`retain_example` と同時には指定できない。比較入力が見つからない、参照版で比較できる戻り値が得られない、または候補がどれも参照版の観測を保てない場合は `reference_repair_unavailable` を併記して確定を見送る。参照版の実行に失敗した場合は `function_result.execution` に実行状態を返し、実行結果を取得できなければ関連する診断を併記する。このとき `function_result.expected` は比較プローブに使った候補の値で、参照版から得た値は `actual` に入る。追加した期待値を参照版から得た場合、成功応答に `example_expectation_source:"reference"` が入る。保証は保存・検査した入力に限る。 [三方式の確認](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/HISTORY_RECOVERY.md#参照版の観測を使って一操作で確定する)

同じ判断を後のセッションでも使う場合は、公開関数を対象とする保持付き要求に `preserve_reference:true` を指定する。対象はネイティブ関数例を検査できるシグネチャに限り、一つの関数に対する有効な方針は一件。方針は通常の `recover` の曖昧な候補に適用し、保存済みの明示例を優先する。依存差し替えを使う比較例には保持付き方針を自動適用しない。例を明示して `recover` する場合も、残る別の組には保存済みの方針を適用できる。

```json
{"kind":"requirement","statement":"この公開関数は判断が必要な入力で従来の戻り値を維持する","targets":[52],"retained":true,"preserve_reference":true,"exit_code":null}
```

十分な証拠と方針から選べる組は質問を省く。一組でも判断が残る場合は未確定の組を返し、全条件を満たす一意の修復ができた時点で全組を確定する。使った保存方針の ID は成功時の `reference_policies` に入る。 [適用範囲を変えた測定](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/HISTORY_RECOVERY.md#保存した互換方針を後の修復に使う)

## 同じ合格版からの定数変更を統合する

MCP とシェルの `apply` に次を渡す。編集中のプロジェクトが一方の枝、`incoming` がもう一方、`base` が分岐直前に保存した共通版。参照は同じディレクトリの通常のスナップショットファイルに限る。正しい共通版の選択は呼び出し側の責務。現行形式には親スナップショットのハッシュがなく、同一の系譜は検証できない。

```json
{"revision":2,"edits":[{"op":"merge_literals","base":"base.spg.json","incoming":"right.spg.json"}]}
```

この操作は単独で送る。3 版の型・参照を検査し、変更が同じ ID の `i32`・`bool`・`size` 定数の値に限られることを確認する。片側だけの変更を残し、同じ値への変更は一つにまとめる。同じ定数に異なる値を求めると、最初の競合 ID と `literal_conflict` 内の `base`・`current`・`incoming` を返す。ノード集合や入口の変更、要求文や関数本体の書き換えは対象外。統合した候補の構造を検査し、保存した実行条件が一つ以上あり全件合格したときだけ受理する。条件が不合格なら通常の診断で要求 ID と失敗内容を返す。検査できる挙動は保存条件の範囲に限られる。

成功応答の `merged_literals` は参照 2 版のリビジョン、新たに採用した定数数 `applied`、両側ですでに一致した変更数 `already_applied` を含む。`verified_requirements` は合格した実行条件の ID。繰り返し適用で値が変わらない場合も、成功した `apply` は通常の確定と同様にリビジョンを一つ進める。JSON Lines では `begin` 後に適用し、`commit` 前に結果を確認できる。失敗時は操作前の作業版と確定版を保持する。
