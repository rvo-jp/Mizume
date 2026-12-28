# ネイティブライブラリのリンクと生成
<!-- authority: agent -->

固定した外部アーカイブの選択・更新、静的ライブラリの生成、ネイティブ生成時に選ばれる実装を扱う。 [C の型と借用・資源の規則](C_INTEROP.md)・[発行の共通条件](DELIVERY.md)

## 外部アーカイブの版を固定する

macOS または GNU/Linux で統合先を固定するには、`c_import.archive` に自己完結した `.a` の SHA-256 を小文字で指定する。MCP サーバーや CLI を起動する側の環境変数 `MIZUME_NATIVE_ARCHIVES` に、実行を許可するアーカイブを置いた絶対ディレクトリを設定する。ファイル名は `<SHA-256>.a` とする。パスやリンカーフラグを SPG の操作から渡す必要はない。

Linux ではターゲット用にビルドした ELF 静的アーカイブを使う。動的ライブラリにリンクする場合は外部依存を PIC でビルドする。 [動的ライブラリの出力名](#動的ライブラリとオブジェクトを生成する)

macOS のユニバーサル静的アーカイブを一つのハッシュで固定できる。Kernel はファイル全体の SHA-256 を確認後、処理系のアーキテクチャに対応するアーカイブを `lipo` で取り出す。取り出したアーカイブに宣言したシンボルがあることを照合してリンクする。取り出せないアーキテクチャには `native_archive_target_unavailable`、対応部分が自己完結の静的アーカイブでなければ `invalid_native_archive` を返す。 [同じ CRC32C 依存での再ビルド](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CRC32C_BENCHMARK.md#macos-の両アーキテクチャで依存を共有する)

複数の宣言で版を共有する場合、`{"kind":"native_archive","name":"Zstandard","sha256":"…"}` にハッシュを置き、`c_import.archive` または `c_resource.archive` に `{"dependency":57}` のような参照を記録する。依存 57 の `sha256` を更新すると、参照する全宣言を候補の版に解決する。旧版のレビューでは旧宣言が指すハッシュを読み、影響の経路にアーカイブの ID を返せる。個別指定には SHA-256 の文字列を使える。

異なる OS や形式の成果物を一つの SPG で使う場合は、`native_archive` で `sha256` の代わりに `targets` を指定する。キーは `aarch64-apple-darwin`、`x86_64-apple-darwin`、`aarch64-unknown-linux-gnu`、`x86_64-unknown-linux-gnu`。値は各ターゲット用の SHA-256。現在のターゲットが未指定なら `native_archive_target_unavailable` で発行を拒否する。各環境は対応するアーカイブを独立に検証する。 [同じ SPG で異なる形式を扱う](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CRC32C_BENCHMARK.md#一つの-spg-で-linux-と-macos-の依存を指定する)

実行ファイルや動的ライブラリを生成するときと、実行例・C 公開例・SPG 関数例を検証するときは、それぞれ到達する外部呼び出しや資源操作を対応するアーカイブにリンクする。Kernel は許可されたディレクトリからアーカイブを一時領域に複製し、実際にリンクへ渡す内容の SHA-256 とシンボルを検査する。版を指定せずに処理系へリンクを委ねると `external_link_required` を返す。実行ファイルでは、実行入口から到達する外部呼び出しと資源操作のアーカイブを用意する。`deliver` は候補のアーカイブをリンクして保存例を実行し、合格した成果物を確定して発行する。保存例を両版で実行するときは、その版が指定するアーカイブを使う。本体を変えずに `archive` だけを更新しても、依存する保存例は変更レビューの対象になる。署名と実装の対応、外部コードの実行に伴うホストへの影響は、アーカイブを許可する側が管理する。

アーカイブを使うネイティブリンクには、対象の標準C++ライブラリを加える。GNU/Linuxでは標準の数値関数を解決するため `libm` も加える。

アーカイブが見つからないか指定した内容と異なる場合、宣言したシンボルがない場合は診断を返す。`artifact:"object"` は引き続き外部リンク用のオブジェクトを生成し、リンク先を選ぶ外部ビルドが依存版を管理する。 [再ビルド手順](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SIMDUTF_OBSERVATIONS.md#同じハッシュでアーカイブを再ビルドする)・[二つの simdutf リリースの検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SIMDUTF_OBSERVATIONS.md#外部ビルドで-simdutf-を差し替える)

## 共有依存の版を更新する

共有の `native_archive` を更新する際に、既存の C 宣言を引き継げるか確かめるには `apply` または `deliver` で `update_native_archive` を使う。

```json
{"op":"update_native_archive","id":12,"header":"include/dependency.h","sha256":"0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"}
```

`id` は共有依存のノード。プロジェクト内の C ヘッダーと、新しい `sha256` またはターゲット別の `targets` を一つ指定する。Kernel はこの依存を直接参照する C インポート、資源経由のインポート、資源の取得と解放を集める。この編集時点の宣言を、ヘッダー内の型と実際に参照する C シンボルに現在のターゲットの Clang で照合し、合う場合に版の指定を更新する。`refactorings` の `native_archive` と `checked_import_symbols` で依存 ID と照合件数を返す。シンボルの欠落、型や名前の不一致では `c_header_binding_mismatch`、引数の宣言が省略されている形式では `unsupported_c_prototype` を返す。

アーカイブの `sha256` または `targets` を変更する場合、すでに外部資源の無効化を宣言した C インポートは、同じ操作の `import_invalidations:[{"import":21,"invalidates":[17]}]` で新版の契約を確認する。省略は `c_import_invalidation_unconfirmed`。同じ資源 ID を指定すれば引き継ぎ、空配列で解除し、新しい無効化も指定できる。対象はこの共有依存の C インポートに限り、重複や別の宣言は `invalid_native_archive_invalidation` で拒否する。Kernel は新しい宣言を使ってすべての資源範囲を再検査してから依存版を更新する。 [依存を変更した回帰試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_archive.py)

ヘッダーがアーカイブに対応することは依存を選定する側が確認する。ヘッダーが読み込む付随ファイルも元の相対配置で用意する。アーカイブのハッシュ、実際のリンク、保存した動作は通常の `deliver` で検査する。ターゲットが複数ある場合は各環境で照合する。 [libdeflate の版更新](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/C_HEADER_BINDINGS.md#引数付きの資源取得と依存更新を検査する)・[Zstandard の版更新](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/ZSTD_RESOURCES.md#二版の発行)

## 動的ライブラリとオブジェクトを生成する

`artifact: "dylib"` は実行入口を必要とせず、各公開宣言から到達する関数だけを生成する。内部関数には LLVM の internal linkage を使う。スカラー演算・局所変数・制御フロー・再帰を扱う。局所配列には固定容量と範囲外の結果を明示できる。到達する Hole、ヒープ配列、範囲外でプロセスを終了する配列操作、バッファ・ファイル操作は生成前に診断する。外部コードには宣言通りの C プロトタイプが必要で、再帰の深さと停止性は呼び出し側も考慮する。`artifact:"dylib"` の出力名は macOS では `.dylib`、GNU/Linux では `.so` または `.so.1` などの数値付き名を使う。macOS のインストール名は `@rpath/<出力ファイル名>`、GNU/Linux の ELF SONAME は出力ファイル名。利用側で探索先を設定し、同名のライブラリを差し替える。 [ネイティブ出力の構成](../ARCHITECTURE.md#ネイティブ出力のアーキテクチャ)・[Apple の動的ロード仕様](https://developer.apple.com/library/archive/documentation/DeveloperTools/Conceptual/DynamicLibraries/100-Articles/RunpathDependentLibraries.html)・[LLVM linkage](https://llvm.org/docs/LangRef.html#linkage-types)

`artifact:"object"` は同じ C 公開宣言で対象環境の Mach-O または ELF の `.o` を生成する。外部の C・C++・Rust プロジェクトからリンクできる。C17 の独立クライアントをリンクし、符号、バイトビュー、4 GiB を超える添字を動的ライブラリと同じ条件で検査した。 [Clang の処理段階](https://clang.llvm.org/docs/CommandGuide/clang.html#stage-selection-options)・[利用側の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_byte_view.py)

動的ライブラリでは、`c_export` からリンカーの公開シンボル一覧も生成する。静的アーカイブの内部で参照する名前はライブラリ内で解決し、動的な利用側に公開する名前は SPG の宣言にそろえる。独自に `.o` をリンクする場合の公開範囲は外部ビルド側で設定する。 [Apple の公開シンボル設定](https://developer.apple.com/library/archive/documentation/DeveloperTools/Conceptual/DynamicLibraries/100-Articles/DynamicLibraryDesignGuidelines.html)

## 確定版の C 公開関数を静的アーカイブにする

`build` またはセッションの `compile` で `artifact:"static_archive"` と拡張子 `.a` の出力名を指定する。確定版から自己完結した C 公開関数の静的アーカイブを生成し、応答の `archive_sha256` に生成したバイト列の SHA-256 を返す。別の Mizume プロジェクトへ渡す場合は、ホストが `<SHA-256>.a` として配置し、利用側が上記の共有依存にその値を指定する。

```json
{"artifact":"static_archive","output":"libprovider.a"}
```

生成した位置独立オブジェクトを、GNU/Linux では GNU `ar`、macOS では Apple `libtool` の決定的な形式でまとめる。既存の出力ファイルがある場合は `output_exists` を返す。公開関数が外部インポートに到達する場合は `static_archive_requires_self_contained_library` を返す。依存のあるライブラリを組み立てる場合は、`object` の出力を利用側のビルドでリンクする。 [GNU ar の形式](https://sourceware.org/binutils/docs/binutils/ar-cmdline.html)・[Apple libtool の形式](https://github.com/apple-oss-distributions/cctools/blob/main/misc/libtool.c)

`deliver` でも `artifact:"static_archive"` を指定できる。[発行の実行例要件](DELIVERY.md#通常の発行と再試行) を適用し、Kernel は候補の `.a` の全メンバーを検証用の共有ライブラリへリンクし、その入口を実行する。合格した場合は、リンクに使った `.a` を発行し、`artifact.sha256` にそのハッシュを返す。承認済みの外部検査を設定した場合は、発行候補の `.a` が検査プログラムに渡る。 [GNU ld の全メンバー指定](https://sourceware.org/binutils/docs/ld/Options.html#index-_002d_002dwhole_002darchive)・[Apple ld のアーカイブ指定](https://github.com/apple-oss-distributions/ld64/blob/main/doc/man/man1/ld-classic.1)・[発行と C++ リンクの試験](../../mizume/tests/session/native.rs)

配布する `.a` と C ヘッダーを同じ確定版から生成する場合は、`overview` に `include_snapshot_sha256:true` を指定し、得られた `revision` と `snapshot_sha256` を渡す。`deliver` を `edits:[]` で使えば、同じ指定を `build` の `artifact:"c_header"` にも渡せる。どちらかが一致しなければファイルを生成しない。発行時に編集する場合は、発行した版を同じ接続から照会する。 [確定版を指定する操作](AGENT_TOOLS.md#mcp-ツール)

## 実行物に選ばれる高速化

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
