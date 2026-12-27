# C と C++ の相互運用
<!-- authority: agent -->

ヘッダーを起点とした宣言、外部依存の承認、借用する資源、ABI と既存ライブラリの動作を扱う。

## C から呼べる動的ライブラリ

独立した根 `c_export` でモジュール公開関数の ID、リンカ上の名前と C の署名を宣言する。`arity` は全引数・戻り値が `int32_t` の署名を引数個数で表し、引数 0 個にも対応する。型を個別に指定する `signature` の `i32`・`u32` はともに SPG の `i32` と全ビットを交換し、C 側での型はそれぞれ `int32_t`・`uint32_t` になる。`i64` は `int64_t`、`size` は `size_t`、[`f64`](DESIGN.md#倍精度浮動小数点) は `double` と対応する。関数名からシンボル名を導くと SPG の表示名変更が既存バイナリに波及し、ビルド時だけ対応表を渡すと後続編集で型の変更を見逃す。SPG に宣言を保存すると、確定時に重複、対象の可視性、引数と戻り値を検査できる。宣言自体の削除・改訂は明示的な編集として可能。過去のバイナリや外部コードが使う宣言との互換性は利用側の試験で確かめる。

`artifact: "dylib"` は実行入口を必要とせず、各公開宣言から到達する関数だけを生成する。内部関数には LLVM の internal linkage を使う。スカラー演算・局所変数・制御フロー・再帰を扱う。局所配列には固定容量と範囲外の結果を明示できる。到達する Hole、ヒープ配列、範囲外でプロセスを終了する配列操作、バッファ・ファイル操作は生成前に診断する。外部コードには宣言通りの C プロトタイプが必要で、再帰の深さと停止性は呼び出し側も考慮する。macOS のインストール名は `@rpath/<出力ファイル名>`、GNU/Linux の ELF SONAME は出力ファイル名。利用側で探索先を設定し、同名のライブラリを差し替える。 [ネイティブ出力の構成](../ARCHITECTURE.md#ネイティブ出力のアーキテクチャ)・[Apple の動的ロード仕様](https://developer.apple.com/library/archive/documentation/DeveloperTools/Conceptual/DynamicLibraries/100-Articles/RunpathDependentLibraries.html)・[LLVM linkage](https://llvm.org/docs/LangRef.html#linkage-types)

`artifact:"object"` は同じ C 公開宣言で対象環境の Mach-O または ELF の `.o` を生成する。外部の C・C++・Rust プロジェクトからリンクできる。C17 の独立クライアントをリンクし、符号、バイトビュー、4 GiB を超える添字を動的ライブラリと同じ条件で検査した。 [Clang の処理段階](https://clang.llvm.org/docs/CommandGuide/clang.html#stage-selection-options)・[利用側の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_byte_view.py)

C および C++ の利用側に配布する宣言は、公開とインポートそれぞれの境界からヘッダーとして生成できる。公開宣言の表記と外部アダプターの型の照合に、同じ SPG 上の署名を使う。 [成果物と照合方法](#c-および-c-向けヘッダーを生成する)

動的ライブラリでは、`c_export` からリンカーの公開シンボル一覧も生成する。静的アーカイブの内部で参照する名前はライブラリ内で解決し、動的な利用側に公開する名前は SPG の宣言にそろえる。独自に `.o` をリンクする場合の公開範囲は外部ビルド側で設定する。 [Apple の公開シンボル設定](https://developer.apple.com/library/archive/documentation/DeveloperTools/Conceptual/DynamicLibraries/100-Articles/DynamicLibraryDesignGuidelines.html)

読み取り専用の引数 `const_bytes` は、C の `const void *, size_t` を 1 個の `byte_view` として渡す。呼び出し中、外部側は非空領域の全バイトが読み取り可能で、解放や競合する書き換えが起きないことを保証する。空ならヌルポインタを渡せる。SPG はビューをローカルで読み取り、別の関数へ同期的に渡せる。C へビューを戻したり、配列へ格納したり、アドレスを取得したりする操作はない。Mizume 内部の関数間の借用は [バイトバッファとファイル](DESIGN.md#バイトバッファとファイル) で定義する。借用を選んだ根拠は [上流実装でのコピー費用](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/API_MIGRATION.md#読み取り専用バイト列の境界コスト)。外部の確保サイズや解放時期は Kernel の検証範囲外にある。

C 公開引数 `mutable_bytes` は `void *, size_t` を書き込み用の `byte_output` に束ねる。`view_len` が容量を返し、`view_write_byte` は評価した添字が容量未満かつ値が 0–255 の場合だけ 1 バイトを書き込んで `true` を返す。条件に外れた場合は書き込み先に触れず `false` を返す。ビューは同期呼び出し中の局所値として扱う。呼び出し側は宣言した範囲の寿命と書き込み可能性、他のスレッドからのアクセスとの同期を保証する。空の範囲にはヌルポインタを使える。同じメモリを指すビューの読み書きも通常の式の評価順で観測される。

この設計の実行記録は固定版から参照できる。 [macOS の C 利用側と互換性試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_library.py)・[GNU/Linux の C 利用側](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CRC32C_BENCHMARK.md#linux-aarch64-で既存の-c-利用側を使う)

## C および C++ 向けヘッダーを生成する

`build` またはセッションの `compile` に `artifact:"c_header"` を渡すと、`c_export` の一覧から C17・C++17 向けの `.h` を生成する。利用側はこのヘッダーをインクルードして動的ライブラリや `.o` とリンクできる。`artifact:"dylib"` の出力名は macOS では `.dylib`、GNU/Linux では `.so` または `.so.1` などの数値付き名を使う。`artifact:"c_import_header"` は `c_import` の一覧を使い、外部アダプターのビルド時に `-include` などで読み込ませる。外部の定義が異なる型を宣言すると、C/C++ コンパイラが矛盾を報告する。例えば、`const_bytes` の 1 引数は `const void *, size_t` に展開する。

ヘッダーは確定版の宣言から生成する。実装の Hole を解決する前や、依存アーカイブを用意する前にも生成できる。生成時に C17 と C++17 の構文を Clang で照合し、予約語やマクロと衝突した宣言は `invalid_c_header` を返す。バイナリだけが入ったアーカイブの型や、外部関数の実行時の効果は、ヘッダーからは確認できない。 [C ABI のデータモデル](#c-から呼べる動的ライブラリ)・[C と C++ の利用側の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_byte_view.py)

ヘッダーから [公開・取り込みの ABI 型](#c-から呼べる動的ライブラリ) を照合するときは、使用するターゲットの Clang で標準のスカラー別名を解決する。ビット幅が同じ異なる C 型を署名の照合で同一視しない。 [C の固定幅整数型](https://www.open-std.org/JTC1/sc22/wg14/www/docs/n2465.pdf#page=12)

### 外部 C が更新するバイト長

バイト引数の長さを C 関数が更新する場合、`c_import.result` で `record`、C 戻り値の `returned` フィールド、`lengths` を指定する。`lengths` の各要素は引数位置 `parameter` と更新後の `size` フィールド `field` を指定する。少なくとも一つのバイト引数を指定し、同じ位置やフィールドを繰り返さない。対応するレコードや型が一致しない場合は `invalid_c_import_result` を返す。 [宣言形式](NODES.md)

指定した長さは各ビューの長さで初期化し、独立した `size_t *` で渡す。指定しないバイト引数は長さを値で渡す。`const_u8_bytes` と `mutable_u8_bytes` のデータポインタは `const uint8_t *` と `uint8_t *` で、SPG の借用型は `byte_view` と `byte_output`。C の戻り値を含むレコードは `unsafe_c_call` 一回で取得し、同じ呼び出しの出力バイトと照合できる。C が返した長さは観測値で、元のビューの容量を変更しない。 [型・幅・出力を照合する試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_archive.py)

空のバイト引数でも C 実装が非ヌルのアドレスを求める場合、`c_import.non_null_empty` に 0 始まりの引数位置を列挙する。長さが 0 でアドレスがヌルの場合、Kernel はその呼び出し中だけ有効な 1 バイトの領域のアドレスを渡す。長さは 0 のまま渡し、空の範囲を読み書きする権限は増えない。既に非ヌルのアドレスはそのまま渡す。同じ位置を繰り返したり、バイト引数以外を指定したりすると `invalid_c_empty_pointer_policy` になる。 [ゼロ長での照合](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_archive.py)

呼び出し先の実装は、この際に渡したポインタを保持せず、借りたバイト範囲を守る契約を負う。返された長さを使う前に、呼び出しの状態と元の容量を確認する。

### C の引数の順序と長さの幅を指定する

`c_import.layout.arguments` では、`signature.params` の各論理引数から、C が受け取る引数を順に指定する。スカラーは `{"part":"value","parameter":1}`、バイト引数は同じ位置について `address` と `length` を各一回指定する。借用する資源のポインタには `{"part":"resource"}` を使う。型に合わない部品、部品の重複や欠落は `invalid_c_argument_layout` になる。`const_char_bytes` と `mutable_char_bytes` は `const char *` と `char *` を使い、SPG では従来のバイトビューを受け取る。

`length` は既定の `size_t` または、C が長さを更新する場合の `size_t *` に展開する。値で受け取る長さに `"encoding":"i32"` を指定すると、Kernel は `INT32_MAX` を超える長さを確認する。超過時は SPG の引数評価後に C 呼び出しを省略し、`layout.on_overflow` で指定した型付きスカラーを返す。レコードを返す宣言では、この場合も各入出力長のフィールドに初期値を入れる。 [並べ替えと 32 ビット境界の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_archive.py)

長さが負のときに別の意味を持たせる C の契約は、ビューの長さの変換では表せない。たとえば `utf8proc_iterate` の負の長さは最大4バイトを調べる指示で、同じ呼び出しに結果を書き込む出力引数もある。この種の呼び出しを扱う設計では、入出力の別名、書き込める範囲、失敗時に残る値を定める。コピーを所有して渡す方式では、保持期間、確保失敗の通知、追加メモリも評価する。 [固定版の utf8proc_iterate の契約](https://github.com/JuliaStrings/utf8proc/blob/8ca6144c85c165987cb1c5d8395c7314e13d4cd7/utf8proc.h#L421-L432)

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

応答の `declared_contracts` は C 公開 ID `export`、関数 ID、仮引数の ID、`result_hole`、長さに対応するフィールド ID を含む。契約用の保持例は公開 ID に結び付ける。同じヘッダーでビルドした外部ライブラリを先に検証し、実装が決まったら `result_hole` を差し替えて、同じ保持例で発行できる。 [既存の共有ライブラリの検査](#既存の共有ライブラリを承認済み契約で検査する)

### 旧ライブラリから保持例を準備する

CLI の `observe-library <contract.spg.json> <shared-library> <public.h> <inputs.json>` は、C 公開 ID `export` を一つと、`cases` に1〜128件の照会を受け取る。各照会は `statement` と `inputs` を持つ。書き込み可能なビューには `{"output":{"initial":[0]}}` のように初期値を渡す。入力と初期出力バイト列の合計は1 MiBまで、入出力の JSON ファイルは16 MiBまで。

既存の直接実行例から入力を選ぶ場合は、`cases` の項目を `{"from_requirement":42}` にする。明示する入力と参照は混在できる。保存例の型付き引数と、出力領域の初期バイトを使う。戻り値と書き込み結果は対象のライブラリから観測し直す。説明が必要なら `statement` を添える。参照した入力にも通常の件数・サイズの上限が適用される。

同じ入力を複数の公開入口で観測する場合は `exports:[6,12]` と `cases` を指定する。入口は重複のない1〜32件。入口とケースの組み合わせを128件までとし、入力と初期出力の1 MiBの上限も全組の合計に適用する。候補は同じリビジョンと共有ライブラリから得た各入口の結果を `exports` にまとめる。`retain_c_observations` は全組を検証し、すべての条件を一つのトランザクションで保持する。応答の `retained_c_observations.exports` に入口ごとの要求 ID を返す。

公開ヘッダーの型を照合し、共有ファイルの写しに対して、各入力を別プロセスで二度実行する。結果は候補ファイルの `cases` に、戻り値・レコード全フィールドと、書き込み可能なバッファ全体の期待バイトとして入る。実行が中断した場合や二回の結果が違う場合は診断を返す。候補とともに SPG のリビジョン・ハッシュとライブラリのハッシュを返し、保存済みの契約は変更しない。

候補を確認した後、`apply` に `{"op":"retain_c_observations","observations":"observed.json"}` を指定する。ファイルはプロジェクト直下に置く。Kernel が作業版のリビジョンと内容を照合し、入力・結果の型を検査して、対象入口にすべての例を保持条件として追加する。応答の `retained_c_observations` は対象公開 ID、記録元ライブラリのハッシュ、追加した要求 ID を含む。二度の一致は具体例の観測を示す。正当な振る舞いとして承認する範囲は要求と独立試験で確認する。 [操作の例](../guide/AGENT_INTEGRATION.md#旧ライブラリから保持例の候補を作る)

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

[配置と発行の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_library.py)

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

## 外部 C 関数をオブジェクトから呼び出す

`c_import` は C シンボル名と型を記録し、`unsafe_c_call` が宣言を参照する。通常の型・引数の順番を検査し、バイトビューをポインタと長さに展開する。`artifact:"object"` では、到達する C 呼び出しを外部ビルドで解決するシンボルとして出力する。リンクする実装と、その C 署名やバイト範囲・寿命・同期の前提には呼び出し側が責任を持つ。シンボルがリンクできても、その外部実装が宣言通りの型と効果を持つ保証は得られない。 [Apple の ARM64 ABI](https://developer.apple.com/documentation/xcode/writing-arm64-code-for-apple-platforms)・[LLVM の呼び出し規約](https://llvm.org/docs/LangRef.html#calling-conventions)

外部呼び出しに達する場合、ファイル効果の検査は外部境界を未確認として扱い、純粋な実装を選ぶ合成の候補から外す。`archive` を指定したインポートは、実行ファイルや動的ライブラリの生成と、実行例・関数例の検証でリンクできる。Kernel は許可されたディレクトリからアーカイブを一時領域に複製し、実際にリンクへ渡す内容の SHA-256 とシンボルを検査する。外部呼び出しを含む一組の関数例は個別のプロセス・作業ディレクトリで実行する。外部アーカイブを利用した結果は次の検証に再利用しない。版の指定がない依存の内部リンクは `external_link_required` を返す。Mizume の読み取り上限は処理系を通るファイル操作に適用され、外部コードの効果・寿命の保証には別途契約が要る。 [設定と使い方](#外部アーカイブの版を固定する)・[リンクの試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_archive.py)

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

アーカイブが見つからないか指定した内容と異なる場合、宣言したシンボルがない場合は診断を返す。`artifact:"object"` は引き続き外部リンク用のオブジェクトを生成し、リンク先を選ぶ外部ビルドが依存版を管理する。 [再ビルド手順](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SIMDUTF_OBSERVATIONS.md#同じハッシュでアーカイブを再ビルドする)・[二つの simdutf リリースの検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SIMDUTF_OBSERVATIONS.md#外部ビルドで-simdutf-を差し替える)

### 承認した静的アーカイブで CRC-32 を高速化する

実行ファイルの生成時に `MIZUME_APPROVED_CRC32_ARCHIVE` を小文字のSHA-256に設定すると、借りたバイト列をIEEE CRC-32の正準更新で畳み込む処理を照合する。状態とオクテットを直接渡す純粋な更新、論理シフトとXOR、下位8ビットの索引、表の256要素をすべて確認する。式や表が一致しない場合はSPGの更新をそのまま生成する。承認アーカイブの配置は `MIZUME_NATIVE_ARCHIVES` の規則に従う。

承認したアーカイブには、対象プラットフォームのzlib ABIを持つ `crc32_z` が必要。ホストはアーカイブのC実装が読み取り専用の借用範囲とIEEE CRCの規約を守ると確認して承認する。処理系は空の範囲を初期値として返し、非空ではzlibの前後の補数変換を適用する。選択した場合は通常の静的リンク計画でSHA-256、自己完結形式、シンボルの所在と一意性を確認する。明示した承認の形式不正、アーカイブの欠落・改変、シンボルの衝突は発行エラーになる。

`deliver` は実際にリンクした候補で保存例を検証し、受理した場合に `crc32:{archive_sha256,folds}` を成果物のSHA-256とともに返す。 `folds` は対象のSPGノードID。最適化された実行例と、同じ承認に依存するGit比較は再実行する。選択した候補には保持型の事前確認を使えない。共有ライブラリの生成には元の純粋な演算を使う。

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

`deliver` でも `artifact:"static_archive"` を指定できる。少なくとも一つの保存済み C 公開関数の実行例が必要。Kernel は候補の `.a` の全メンバーを検証用の共有ライブラリへリンクし、その入口を実行する。合格した場合は、リンクに使った `.a` を発行し、`artifact.sha256` にそのハッシュを返す。承認済みの外部検査を設定した場合は、発行候補の `.a` が検査プログラムに渡る。 [GNU ld の全メンバー指定](https://sourceware.org/binutils/docs/ld/Options.html#index-_002d_002dwhole_002darchive)・[Apple ld のアーカイブ指定](https://github.com/apple-oss-distributions/ld64/blob/main/doc/man/man1/ld-classic.1)・[発行と C++ リンクの試験](../../mizume/tests/session/native.rs)

配布する `.a` と C ヘッダーを同じ確定版から生成する場合は、`overview` に `include_snapshot_sha256:true` を指定し、得られた `revision` と `snapshot_sha256` を渡す。`deliver` を `edits:[]` で使えば、同じ指定を `build` の `artifact:"c_header"` にも渡せる。どちらかが一致しなければファイルを生成しない。発行時に編集する場合は、発行した版を同じ接続から照会する。 [確定版を指定する操作](AGENT_TOOLS.md#mcp-ツール)

## C の資源を範囲内で使う

外部 C が返す不透明なポインタは、取得成功側のスコープ ID と宣言された資源の ID を組にして追跡する。ハンドルは通常の SPG 値として格納・返却する代わりに、許可した C 呼び出しの引数にだけ変換する。これにより、値の移動・汎用ポインタの別名解析を導入する前に、同じ資源の再利用、解放順、スコープ外参照の診断が可能になる。資源のアーカイブは取得・解放・借用操作で共有する。一つの宣言を更新すると、旧版と候補版の実行、成果物の版指定、変更範囲の照会が同じ依存差分を参照する。

`c_resource` にポインタの種類 `c_tag`、ポインタを返す `acquire`、同じポインタを受け取る `release` を指定する。`c_tag` には C の構造体タグを使う。TurboJPEG の `tjhandle` のように宣言を解決すると `void *` になる場合は `"c_tag":"void"` を使う。借用には引き続き対応する資源の ID と有効なスコープが必要となる。`import_c_header` は `void *` と構造体ポインタや `const void *` を区別する。 [TurboJPEG の直接接続](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/TURBOJPEG_MODE_STATE.md#ハンドル内に移った画像ヘッダー情報)

取得の引数型は `acquire_params` に順番どおり指定する。スカラーの `i32`、`u32`、`i64`、`size`、`f64` と、読み取り専用の `const_bytes`、`const_u8_bytes`、`const_char_bytes` を使える。バイト引数は `byte_view` を受け取り、C のポインタと直後の `size_t` に展開する。空のビューではヌルポインタもあり得る。C アダプターは取得呼び出しが戻る前にバイト列の使用を終える。取得後にも必要な場合は外部側で内容をコピーする。

`acquire_params` の省略時は引数を取らない。`release_returns` は `i32`、`u32`、`i64`、`size` のいずれかで、省略時は `void`。資源の `archive` は取得・解放・借用呼び出しに共通の版を指定する。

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

## C 公開関数の固定引数付き入口

`bind_c_argument` は公開中の C シンボルを指定し、その引数を一つ固定した委譲関数を同じモジュールに追加する。引数の位置は C シグネチャの 0 起点で、ポインタと長さを束ねる `const_bytes` は 1 項目と数える。固定できる型は `i32` と `u32`。符号なし上位ビットを使う値は、同じ 32 ビット列を持つ符号付き整数で渡す。

```json
{"op":"bind_c_argument","symbol":"XXH32","variant":"XXH32_unseeded","argument":1,"value":0}
```

`inherit_examples:true` を加えると、固定する位置に同じ値を渡す保持例を旧 C 公開宣言とその実装関数から選ぶ。その引数だけを除き、残りの入力と期待値を新しい C 公開宣言の条件として保存する。実行時だけ依存を差し替える例は引き継がない。同じ入力と期待値の組は一件にまとめ、`inherited_examples` に件数を返す。`verify:true` または `deliver` を使うと、新しい C の入口でこれらの条件を実行する。

`retain_delegation` に要求の文面を渡すと、新しい C 公開宣言を対象に、委譲先、固定する位置と値、残りの引数の順序を保存する。保持した条件の ID は `delegation_requirement` に入る。同じ C シグネチャのまま別の実装を公開した場合も、Kernel は新しい結び付けで条件を検査する。条件は `{"function":ID,"argument":位置,"value":固定値}` として保存できる。

元の C 宣言と関数を保持し、固定した項目以外の仮引数と ABI を宣言順で引き継ぐ。名前の衝突、位置や型の不一致は編集前の作業版を保持して拒否する。戻り値の `id` は新しい C 公開宣言の ID。MCP の `apply` では該当する `inserted` 項目に入る。既存の保存例を同時に検証するには `verify:true` を使う。

## 既存の共有ライブラリを承認済み契約で検査する

`mizume check-library <approved.spg.json> <shared-library> [public.h]` で、外部ビルドした共有ライブラリを検証する。

第3引数の公開ヘッダーを指定すると、対象シンボルの C 宣言を Clang で照合してから実行する。契約ファイルの関数本体は型付き Hole でもよい。対象は C 公開宣言に直接結び付いた保持例で、出力バッファには期待バイトを記録する。

配布物への公開名のリンクを先に確かめる場合は、使用する構成で必須の名前と元のヘッダーを `check-header-link` に渡す。関数ごとの実行例を用意する前に検査できる。 [リンクの確認](#公開ヘッダーで配布ライブラリのリンクを確認する)

指定ファイルの写しを作成して各例を実行し、全件合格で終了コード 0 を返す。戻り値とバッファの観測は専用の出力ファイルで受け取り、ライブラリの標準出力・標準エラーから独立して判定する。レスポンスの `baseline_evidence` は、契約のハッシュ、照合したライブラリの SHA-256、合格した保持例の ID を含む。失敗例は同じ診断コードと要約で確認できる。相対パスで配布物内の依存を読み込むライブラリには、`--bundle dist/runtime.json` を指定する。 [配布物の指定と検査](#配布物のファイル配置も引き継ぐ)

Mizume で同じ公開境界を実装する場合、応答の `baseline_evidence` の値を承認対象の SPG と同じ Git コミットに保存し、`deliver` の `preserve_from` と `baseline_evidence` に指定できる。発行時に候補ライブラリを実行する。 [zlib の Rust・C++ からの引き継ぎ](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/ZLIB_COUNTS.md#既存言語でビルドした旧版を引き継ぐ)
