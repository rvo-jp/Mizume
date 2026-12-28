# C と C++ の相互運用
<!-- authority: agent -->

C の公開署名と借用の条件、ネイティブ成果物、外部依存を扱う。ヘッダーの入出力と既存ライブラリの観測は [C の契約を作成・検証する](C_CONTRACTS.md) を参照。

## C から呼べる動的ライブラリ

独立した根 `c_export` でモジュール公開関数の ID、リンカ上の名前と C の署名を宣言する。`arity` は全引数・戻り値が `int32_t` の署名を引数個数で表し、引数 0 個にも対応する。型を個別に指定する `signature` の `i32`・`u32` はともに SPG の `i32` と全ビットを交換し、C 側での型はそれぞれ `int32_t`・`uint32_t` になる。`i64` は `int64_t`、`size` は `size_t`、[`f64`](DESIGN.md#倍精度浮動小数点) は `double` と対応する。関数名からシンボル名を導くと SPG の表示名変更が既存バイナリに波及し、ビルド時だけ対応表を渡すと後続編集で型の変更を見逃す。SPG に宣言を保存すると、確定時に重複、対象の可視性、引数と戻り値を検査できる。宣言自体の削除・改訂は明示的な編集として可能。過去のバイナリや外部コードが使う宣言との互換性は利用側の試験で確かめる。

`artifact: "dylib"` は実行入口を必要とせず、各公開宣言から到達する関数だけを生成する。内部関数には LLVM の internal linkage を使う。スカラー演算・局所変数・制御フロー・再帰を扱う。局所配列には固定容量と範囲外の結果を明示できる。到達する Hole、ヒープ配列、範囲外でプロセスを終了する配列操作、バッファ・ファイル操作は生成前に診断する。外部コードには宣言通りの C プロトタイプが必要で、再帰の深さと停止性は呼び出し側も考慮する。`artifact:"dylib"` の出力名は macOS では `.dylib`、GNU/Linux では `.so` または `.so.1` などの数値付き名を使う。macOS のインストール名は `@rpath/<出力ファイル名>`、GNU/Linux の ELF SONAME は出力ファイル名。利用側で探索先を設定し、同名のライブラリを差し替える。 [ネイティブ出力の構成](../ARCHITECTURE.md#ネイティブ出力のアーキテクチャ)・[Apple の動的ロード仕様](https://developer.apple.com/library/archive/documentation/DeveloperTools/Conceptual/DynamicLibraries/100-Articles/RunpathDependentLibraries.html)・[LLVM linkage](https://llvm.org/docs/LangRef.html#linkage-types)

`artifact:"object"` は同じ C 公開宣言で対象環境の Mach-O または ELF の `.o` を生成する。外部の C・C++・Rust プロジェクトからリンクできる。C17 の独立クライアントをリンクし、符号、バイトビュー、4 GiB を超える添字を動的ライブラリと同じ条件で検査した。 [Clang の処理段階](https://clang.llvm.org/docs/CommandGuide/clang.html#stage-selection-options)・[利用側の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_byte_view.py)

公開宣言の表記と外部アダプターの型の照合に、同じ SPG 上の署名を使う。 [ヘッダーの生成と照合](C_CONTRACTS.md#c-および-c-向けヘッダーを生成する)

動的ライブラリでは、`c_export` からリンカーの公開シンボル一覧も生成する。静的アーカイブの内部で参照する名前はライブラリ内で解決し、動的な利用側に公開する名前は SPG の宣言にそろえる。独自に `.o` をリンクする場合の公開範囲は外部ビルド側で設定する。 [Apple の公開シンボル設定](https://developer.apple.com/library/archive/documentation/DeveloperTools/Conceptual/DynamicLibraries/100-Articles/DynamicLibraryDesignGuidelines.html)

読み取り専用の引数 `const_bytes` は、C の `const void *, size_t` を 1 個の `byte_view` として渡す。呼び出し中、外部側は非空領域の全バイトが読み取り可能で、解放や競合する書き換えが起きないことを保証する。空ならヌルポインタを渡せる。SPG はビューをローカルで読み取り、別の関数へ同期的に渡せる。C へビューを戻したり、配列へ格納したり、アドレスを取得したりする操作はない。Mizume 内部の関数間の借用は [借用の規則](MEMORY.md#局所バッファを借りる) で定義する。借用を選んだ根拠は [上流実装でのコピー費用](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/API_MIGRATION.md#読み取り専用バイト列の境界コスト)。外部の確保サイズや解放時期は Kernel の検証範囲外にある。

C 公開引数 `mutable_bytes` は `void *, size_t` を書き込み用の `byte_output` に束ねる。[容量と書き込みの規則](MEMORY.md#借りたバイト列の操作) を適用する。ビューは同期呼び出し中の局所値として扱う。呼び出し側は宣言した範囲の寿命と書き込み可能性、他のスレッドからのアクセスとの同期を保証する。空の範囲にはヌルポインタを使える。

この設計の実行記録は固定版から参照できる。 [macOS の C 利用側と互換性試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_library.py)・[GNU/Linux の C 利用側](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CRC32C_BENCHMARK.md#linux-aarch64-で既存の-c-利用側を使う)

## 外部 C が更新するバイト長

バイト引数の長さを C 関数が更新する場合、`c_import.result` で `record`、C 戻り値の `returned` フィールド、`lengths` を指定する。`lengths` の各要素は引数位置 `parameter` と更新後の `size` フィールド `field` を指定する。例えば `{"record":48,"returned":49,"lengths":[{"parameter":0,"field":50}]}` は引数位置0の長さをフィールド50へ保存する。`lengths[].parameter` は C 宣言の論理引数を0から数え、バイト引数を選ぶ。`returned` と `lengths` でレコードの全フィールドを一度ずつ指定する。少なくとも一つの長さを指定し、同じ引数位置を繰り返さない。対応するレコードや型が一致しない場合は `invalid_c_import_result` を返す。

指定した長さは各ビューの長さで初期化し、独立した `size_t *` で渡す。指定しないバイト引数は長さを値で渡す。`const_u8_bytes` と `mutable_u8_bytes` のデータポインタは `const uint8_t *` と `uint8_t *` で、SPG の借用型は `byte_view` と `byte_output`。C の戻り値を含むレコードは `unsafe_c_call` 一回で取得し、同じ呼び出しの出力バイトと照合できる。C が返した長さは観測値で、元のビューの容量を変更しない。C 実装はデータと長さのポインタを保持せず、借りた範囲を守る。返された長さを使う前に呼び出しの状態と元の容量を確認する。 [型・幅・出力を照合する試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_archive.py)

空のバイト引数でも C 実装が非ヌルのアドレスを求める場合、`c_import.non_null_empty` に 0 始まりの引数位置を列挙する。長さが 0 でアドレスがヌルの場合、Kernel はその呼び出し中だけ有効な 1 バイトの領域のアドレスを渡す。長さは 0 のまま渡し、空の範囲を読み書きする権限は増えない。既に非ヌルのアドレスはそのまま渡す。同じ位置を繰り返したり、バイト引数以外を指定したりすると `invalid_c_empty_pointer_policy` になる。 [ゼロ長での照合](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_archive.py)

## C の引数の順序と長さの幅を指定する

`c_import.layout.arguments` では、`signature.params` の各論理引数から、C が受け取る引数を順に指定する。スカラーは `{"part":"value","parameter":1}`、バイト引数は同じ位置について `address` と `length` を各一回指定する。借用する資源のポインタには `{"part":"resource"}` を使う。型に合わない部品、部品の重複や欠落は `invalid_c_argument_layout` になる。`const_char_bytes` と `mutable_char_bytes` は `const char *` と `char *` を使い、SPG では従来のバイトビューを受け取る。

`length` は既定の `size_t` または、C が長さを更新する場合の `size_t *` に展開する。値で受け取る長さに `"encoding":"i32"` を指定すると、Kernel は `INT32_MAX` を超える長さを確認する。超過時は SPG の引数評価後に C 呼び出しを省略し、`layout.on_overflow` で指定した型付きスカラーを返す。レコードを返す宣言では、この場合も各入出力長のフィールドに初期値を入れる。 [並べ替えと 32 ビット境界の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_archive.py)

C 側でポインタと長さが離れた順序や、値渡しの符号付き32ビットの長さも扱う。引数の対応を `c_export.layout.arguments` に保存し、ヘッダー生成・公開ラッパー・実行例が同じ対応を使う。符号付き長さを使う宣言には、負の長さを受け取った際に返す `on_negative_length` を指定する。生成するラッパーはビューや出力を使う前に検査し、負の長さがあれば指定したスカラーを返す。

長さが負のときに別の意味を持たせる C の契約は、ビューの長さの変換では表せない。たとえば `utf8proc_iterate` の負の長さは最大4バイトを調べる指示で、同じ呼び出しに結果を書き込む出力引数もある。この種の呼び出しを扱う設計では、入出力の別名、書き込める範囲、失敗時に残る値を定める。コピーを所有して渡す方式では、保持期間、確保失敗の通知、追加メモリも評価する。 [固定版の utf8proc_iterate の契約](https://github.com/JuliaStrings/utf8proc/blob/8ca6144c85c165987cb1c5d8395c7314e13d4cd7/utf8proc.h#L421-L432)

## C の利用側へバイト長を返す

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

Linux ではターゲット用にビルドした ELF 静的アーカイブを使う。動的ライブラリにリンクする場合は外部依存を PIC でビルドする。 [動的ライブラリの出力名](#c-から呼べる動的ライブラリ)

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

`build` またはセッションの `compile` で `artifact:"static_archive"` と拡張子 `.a` の出力名を指定する。確定版から自己完結した C 公開関数の静的アーカイブを生成し、応答の `archive_sha256` に生成したバイト列の SHA-256 を返す。別の Mizume プロジェクトへ渡す場合は、ホストが `<SHA-256>.a` として配置し、利用側が上記の共有依存にその値を指定する。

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
