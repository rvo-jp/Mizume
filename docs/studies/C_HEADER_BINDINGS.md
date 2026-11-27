# C ヘッダーから境界の宣言を作る

エージェントは、C の引数を Mizume のどの値、バイトビュー、資源として扱うかを指定する。Kernel は Clang が解釈したプロトタイプから、スカラーの幅、ポインタの型、長さを値と参照のどちらで渡すか、実際の引数順を取り出す。生成した宣言を上流ヘッダーと合わせて再度 Clang に通し、呼び出し側の SPG も検証する。既存の宣言を更新する場合はインポートの ID が残る。 [操作形式](../PROTOCOL.md#外部の-c-ヘッダーから宣言を作る)・[Clang の構文木](https://clang.llvm.org/docs/IntroductionToTheClangAST.html)

## 実ライブラリでの照合

同じ論理引数を明示する手書きの Mizume 宣言と比べた。LZ4 と Zstandard はヘッダーと照合する編集そのものの非整形 JSON バイト数、zlib は旧条件の照合も指示する発行時の MCP 要求全体を数えた。CI でのヘッダー準備費用、対話の往復、モデルの総トークン数は各数値に含まれない。 [計測データ](../measurements/c-header-bindings.json)

| 対象 | 手書き | ヘッダーから生成 | 生成版で照合した条件 |
| --- | ---: | ---: | --- |
| LZ4 1.10.0 の宣言 | 405 B | 241 B | 旧・新の C 入口を独立の試験で 60 件、改訂した発行計画で 61 件 |
| Zstandard 1.5.5 の二つの宣言 | 344 B | 351 B | 1.5.5・1.5.7 の保持例を各 26 件、両リリースの利用側から各 13 件 |
| zlib 1.2.9 の詳細追加を発行 | 33,323 B | 33,368 B | 保持例 351 件、旧版から引き継いだ 117 件を再検証 |
| zlib 1.3.2 への依存更新を発行 | 784 B | 829 B | 旧版の保持例 351 件を再検証、公開中の各入口を独立の利用側から 126 件ずつ |

LZ4 は `char *`、入力長・出力容量の `int`、スカラーの順序を生成した。Zstandard は `size_t` と、型別名で表された不透明な資源ポインタを解決した。zlib は旧版の `uLong` 系と新版の `z_size_t` 系を同じ SPG 上の型に変換し、従来のインポート ID を維持した。公開観測の結果は各手順で一致した。マクロや可変長引数、範囲外の位置、引数位置の重複を別の試験に入れ、誤ったグループでは作業版を更新しないことを確認した。 [LZ4 の作業](LZ4_COMPATIBILITY.md#上流-c-ライブラリを直接呼ぶ)・[Zstandard の二版](ZSTD_RESOURCES.md#二版の発行)・[zlib の三版](ZLIB_COUNTS.md)・[回帰試験](../../benchmarks/native/test_native_archive.py)

型・幅・物理順の転記は処理系に移せた。LZ4 では指定も短くなった。Zstandard や zlib の場合、資源、二つの長さとバッファー、戻り値の意味は引き続き設計上の指定に含まれ、送るテキストは増えた。同じ型の位置を入れ替えても、生成したプロトタイプの型は一致し得る。利用側の保持例や独立試験はこの種類の誤りを調べる。C/C++ コンパイラはヘッダーを直接読み込めるため、成熟した既存バインディングと比較する際は、型転記だけの有無に加え、意味上の対応、回帰検出までに手で行う仕事と費用を測る。

## CRC32C の公開宣言を生成する

Google CRC32C の公開 C 関数2件と下流レコード関数2件について、Kernel がヘッダーから公開宣言を生成した。エージェント向けの操作では、ヘッダーと C シンボルごとの実装関数 ID を指定する。Kernel が C の符号・幅とバイトビューのポインタ型・長さ位置を取り出し、生成宣言と物理シンボルを Clang で照合する。実行試験では、引数順、書き込み可能性、アセンブラー名、内部リンケージの想定を外れた指定を拒否して確定版を保持した。 [公開操作](../PROTOCOL.md#c-ヘッダーに合う公開宣言を作る)

| 宣言を作る段階 | 型を含む手書き編集 | ヘッダーから生成 |
| --- | ---: | ---: |
| 元の2件 | 285 B | 147 B |
| 下流追加の2件 | 340 B | 161 B |

同じ上流アーカイブを使い、両手順の最終 SPG がバイト単位で一致した。C・C++ の利用側と公開シンボルを照合し、既存 API の852観測と下流 API 追加後の568観測で結果が一致した。アーカイブ側に挿入した故障の発行拒否も一致した。計測は公開宣言を作る編集部分の JSON に限る。ヘッダーの準備、関数 ID の決定、SPG の実装、意味上の役割の確認はこの計測に含めない。 [同一アーカイブでの対比較](../measurements/crc32c-header-exports.json)・[利用側の採点](../benchmarks/CRC32C_BENCHMARK.md#mizume-での導入と改訂の事前検証)

## バイト処理の公開入口を組み立てる

CRC32C の既存公開関数と下流ヘッダーを指定し、通信用と保存用の二つの実装、仮引数、公開宣言を生成した。各入口でヘッダーからペイロードへ更新状態を渡す構築を、38編集・2,670バイトの手組みと1編集・189バイトの生成で照合した。どちらも旧 API の保存例24件と、既存・下流の外部利用側1,420件に合格した。生成版では各入口の委譲先と入力順を保持し、同じ型のビューを二回使う改変を確定前に拒否した。 [使用方法](../PROTOCOL.md#c-ヘッダーからバイト処理の公開入口を作る)・[構築と採点の記録](../measurements/crc32c-pipelines.json)

保存用だけヘッダーを対象外にする構築も、`views:[1]` を指定して同じ1編集で生成した。既存・下流の C 利用側の結果は、保存用だけを改訂する要求に一致した。ここで計測したのは構築操作の JSON 配列のバイト数。エージェントが操作を見つけ、適用し、確定を確認する費用は別の比較で調べる。 [エージェント比較](../benchmarks/CRC32C_BENCHMARK.md#公開入口の構築を引き受ける)

## 保存例のない公開関数も実物とリンクする

stb_image は2020年に画像の上下反転をスレッドごとに指定する入口を追加した。2021年に同じ方針を二つの PNG 設定に適用したとき、うち一つはヘッダーの宣言と実装の公開名が食い違った。ライブラリ単体はビルドできた。2022年に Clang のプロトタイプ警告とともに報告され、2023年に公開名が修正された。 [最初の追加](https://github.com/nothings/stb/commit/eb48fbdcede98f93dab3a5e42ce5b0072b739cf1)・[PNG 設定の追加](https://github.com/nothings/stb/commit/2c8cd33e2eb331f94c27c0cbe79694216f434339)・[報告](https://github.com/nothings/stb/issues/1276)・[修正](https://github.com/nothings/stb/commit/4d160de463003e8e35660eeb1ed4891419dddbdb)

各版の変更していないヘッダーを使い、PNG を有効にした共有ライブラリをビルドした。Mizume の `check-header-link` は、指定したプロトタイプから配布物にリンクできるかを照合した。ライブラリのコンストラクターや対象関数は実行しない。公開宣言を呼ぶ C、C++、Rust の利用側も同じライブラリとリンクした。

| 版 | 対象名 | Mizume・C・C++・Rust のリンク判定 |
| --- | ---: | --- |
| 最初の追加前 | 3 | 合格 |
| 最初の追加 | 4 | 合格 |
| PNG 設定を追加 | 6 | `stbi_set_unpremultiply_on_load_thread` の解決に失敗 |
| 公開名の修正後 | 6 | 合格 |
| 修正後、スレッド固有の設定を無効にする構成 | 3 | プロセス全体の設定に合格。スレッド固有名を要求した対照は拒否 |

Clang の `-Werror=missing-prototypes` も、問題の版で異なる実装名を検出し、ほかの版では合格した。配布物だけでもリンクを検査でき、必要な名前ごとに利用側を手書きする工程を省ける。同じ検査は既存 CI でも用意できる。Linux のバイナリ同士の ABI 比較には Libabigail などを利用できる。この試験の保証範囲は、指定したビルド構成におけるシンボルの解決。スレッド内の値の挙動やメモリ安全性は別の検証となる。 [実測全件](../measurements/stb-header-link.json)・[リンク操作](../PROTOCOL.md#公開ヘッダーで配布ライブラリのリンクを確認する)・[Clang の診断](https://clang.llvm.org/docs/DiagnosticsReference.html#wmissing-prototypes)・[Libabigail](https://sourceware.org/libabigail/manual/abidiff.html)

```sh
python3 -m benchmarks.compatibility.stb_header_link /path/to/stb
```

## 引数付きの資源取得と依存更新を検査する

libdeflate の `libdeflate_alloc_compressor(int)` を、Mizume の `c_resource.acquire_params` と `with_c_resource.args` で呼んだ。Kernel が取得の型と引数の順序を検査する。成功時は同じハンドルを公開圧縮処理の範囲内で貸し出し、その範囲を出るときに解放する。取得がヌルなら公開関数は 0 を返す。上流の二版で、生成した取得・借用・解放の宣言を実際のヘッダーと合わせて C17 と C++20 で検査した。 [資源の操作](../PROTOCOL.md#c-の資源を範囲内で使う)・[libdeflate 1.19](https://github.com/ebiggers/libdeflate/blob/v1.19/libdeflate.h)・[libdeflate 1.20](https://github.com/ebiggers/libdeflate/blob/v1.20/libdeflate.h)

公開する `compress_once` は、圧縮レベル、入力・長さ、出力・容量を受け取る。二種類のデータ、七つの長さ、八つの圧縮レベル、三つの出力容量を組み合わせた。zlib で圧縮データ全体を伸長して元のバイト列と照合し、圧縮可能な例の出力長、有効範囲の外側、無効レベルのときの戻り値と無書き込みを同じ C 検査で確認した。二版で圧縮後のバイト列が異なる場合も、利用側の条件で判定する。

macOS arm64 で v1.19 と v1.20 を発行し、それぞれ独立の336件に合格した。二版の切り替えでは `update_native_archive` に新版のヘッダーとアーカイブのハッシュを渡した。Kernel が既存の共有依存の宣言を集め、取得・圧縮・解放の3シンボルを照合して一編集で更新した。C++ の `std::unique_ptr` と Rust の `Drop` を用いた実装も、各336件に合格した。 [依存の更新操作](../PROTOCOL.md#外部アーカイブの版を固定する)

更新後、受け取ったレベルを定数 0 に置き換えた候補は、型検査と容量 0 の保持例を満たした。独立した発行検査では無効レベルでの書き込みを検出した。版と発行先は保持され、構造化された診断には観測した圧縮レベル −2,147,483,648、入力長 0、容量 8,192、書き込んだ長さ 11 が入った。 [試行コードと採点器](../../benchmarks/compatibility/libdeflate_resource.py)・[二版の計測データ](../measurements/libdeflate-resource.json)

通常経路の取得・解放の生成を Kernel に移せることを示す。試行の対象は値で渡すスカラーの取得引数であり、ポインタとコールバックを受け取る上流の別の入口は扱っていない。依存更新の指示、発行試験の保守、エージェントの開発費用は別に測る。

```sh
python3 -m benchmarks.compatibility.libdeflate_resource /path/to/libdeflate-1.19 /path/to/libdeflate-1.20
```

各リポジトリは対応するリリースをチェックアウトする。CMake、Clang、Rust と、`uncompress2` を提供する zlib の開発環境を使う。macOS では静的アーカイブを `libtool -static -D` でまとめる。同じ環境の別ディレクトリで二回作ると、各版の依存アーカイブと発行物のハッシュ、診断を含む JSON 全体が一致した。

### 共有の確保方針を資源ごとに分ける

libdeflate v1.18 の公開 API はプロセス共通のアロケータを設定し、その設定時に圧縮器と伸長器が存在しないことを要求する。v1.19 は圧縮器・伸長器ごとの設定を追加した。後者を使うと、ホストが指定した既定のアロケータを維持したまま、個別の圧縮器に別の確保・解放関数を指定できる。 [v1.18 のヘッダー](https://github.com/ebiggers/libdeflate/blob/v1.18/libdeflate.h)・[v1.19 のヘッダー](https://github.com/ebiggers/libdeflate/blob/v1.19/libdeflate.h)・[v1.19 の発行](https://github.com/ebiggers/libdeflate/releases/tag/v1.19)

上流の v1.18・v1.19・v1.20 をビルドし、ホスト、新しい利用者、ホストの順に同一プロセスで圧縮器を確保した。確保の上限を利用者にだけ適用し、三つの圧縮器の生存期間を重ねた。確保に成功した各圧縮器で正常データ9件を圧縮し、独立の zlib で伸長して元のバイト列と比較した。利用者の圧縮器を先に解放し、確保元ごとの試行・成功・失敗・解放を照合した。

| 方式 | 対象 | 利用者だけ確保に失敗させた結果 |
| --- | --- | --- |
| ホスト既定値を利用 | 三版 | 利用者もホストのアロケータを使い、全員が確保に成功 |
| 共通の既定値を上書き | 三版 | ホストも利用者のアロケータを使い、全員が確保に失敗 |
| ホストと協調して起動時に振り分けを登録 | 三版 | 利用者だけ失敗し、ホストの18件の伸長照合が一致 |
| 上流の資源ごとの設定を使用 | v1.19・v1.20 | 利用者だけ失敗し、ホストの18件の伸長照合が一致 |

両方のアロケータが許可されたとき、後二方式は各試行27件の伸長照合に合格した。C++ と Rust から同じ v1.19・v1.20 の資源ごとの設定を呼ぶと、成功・失敗の両条件で C と同じ確保・解放の観測になった。起動時に振り分ける方式では、ホストが専用のコールバックを登録できることが追加の前提になる。上流の資源ごとの API があれば、このケースでは既存言語の境界設定で対応できる。Mizume によるコールバックの生成や静的な効果検査、複数スレッドでの同時実行、移行の総費用は今回の計測範囲外。 [30試行の条件と結果](../measurements/libdeflate-allocator-scope.json)

```sh
python3 -m benchmarks.compatibility.libdeflate_allocator_scope /path/to/libdeflate-1.18 /path/to/libdeflate-1.19 /path/to/libdeflate-1.20
```

### 解放で初めて分かる SQLite の失敗を伝える

SQLite の `INSERT … RETURNING` では、`sqlite3_step` が行を返した時点では、書き込みが完了していないことがある。3.44.2、3.45.0、3.45.1 の上流版を使い、ロールバックジャーナルで読取接続がロックを保持する場合を再現した。別の接続から保存行を読み直し、API の状態と照合した。 [SQLite の `RETURNING`](https://sqlite.org/lang_returning.html#acid_changes)・[SQLite の `reset`](https://sqlite.org/c3ref/reset.html)・[SQLite の `finalize`](https://sqlite.org/c3ref/finalize.html)

| 再現条件 | `step` | `finalize` または `reset` | 保存された行 ID |
| --- | --- | --- | --- |
| 読取ロックなし | `SQLITE_ROW` | `SQLITE_OK` | 1、2 |
| 文を閉じるまで読取ロックを保持 | `SQLITE_ROW` | `SQLITE_BUSY` | 1 |
| 行を取得したあと、文を閉じる前に読取ロックを解放 | `SQLITE_ROW` | `SQLITE_OK` | 1、2 |
| 主キーの重複 | `SQLITE_CONSTRAINT` | `SQLITE_CONSTRAINT` | 1 |

`reset` が失敗した場合でも、そのあとに呼んだ `finalize` は `SQLITE_OK` だった。失敗の判定には状態を変えた操作の戻り値を記録する必要がある。三版とも表の結果は一致した。 [三版の観測](../measurements/sqlite-finalize.json)

Mizume は `require_release_result:true` を資源の宣言に置き、スコープの終了時に `sqlite3_finalize` の結果を型付きの局所変数へ代入する。利用側では、`step` が `SQLITE_ROW` のときに完了の結果を公開する。受け取り先を省いた変更は型検査で拒否した。受け取りの必須指定も外した候補は、ロックを保持した例で `SQLITE_BUSY` の代わりに成功を返し、保存例により拒否された。いずれも確定済みの版と発行先を保持した。

三版とも、Mizume の発行で5シンボルと5件の公開条件を検査した。二回の依存更新は各一編集で、旧版の条件を維持した。Rust は明示的な `finish` と `Drop`、C++ は `unique_ptr` から所有権を取り出して `finalize` を一度呼ぶ方法を使った。三方式とも、取得不能を含む5条件で戻り値と保存状態が一致した。Mizume は解放の呼び出しと結果の受け取りを各スコープで検査できる。結果に応じた処理は利用側の仕様であり、修正・保守にかかる総費用は未計測。 [資源の宣言と捕捉](../PROTOCOL.md#c-の資源を範囲内で使う)・[比較コード](../../benchmarks/compatibility/sqlite_finalize.py)

### 接続が残る SQLite の `close` を再試行する

SQLite の `sqlite3_close` は未終了の文がある接続では `SQLITE_BUSY` を返し、接続を開いたままにする。`sqlite3_close_v2` は接続を利用不能にし、関連する文などが終了したあとに解放する。前節の `sqlite3_finalize` は実行結果にかかわらず文を破棄するため、戻り値だけで所有権の扱いを決めると誤る。 [SQLite の接続の解放](https://sqlite.org/c3ref/close.html)・[文の解放](https://sqlite.org/c3ref/finalize.html)

3.44.2、3.45.0、3.45.1 で、未終了の `SELECT` を持つ接続を閉じた。`SQLITE_BUSY` を受けた回復ブロックから同じ接続の文を実行し、値 `7` を読んで文を終了すると、二回目の `close` は成功した。回復ブロックが文を残す条件では二回目も `SQLITE_BUSY` となり、`close_v2` に引き継いだ。回復ブロックを省いた条件では一回目の `SQLITE_BUSY` のあとに引き継いだ。遅延解放では文が残る間、SQLite が管理するメモリが残り、文を終了すると試験前の量に戻った。

| 条件 | `close` の試行 | 回復ブロック | `close_v2` | 公開した状態 |
| --- | ---: | ---: | ---: | --- |
| 未終了の文なし | 1 | 0 | 0 | `SQLITE_OK` |
| 回復ブロックが文を終了 | 2 | 1 | 0 | `SQLITE_OK` |
| 回復ブロックが文を残す | 2 | 1 | 1 | `SQLITE_BUSY` |
| 回復ブロックを省略 | 1 | 0 | 1 | `SQLITE_BUSY` |
| 取得不能 | 0 | 0 | 0 | 試験用の取得失敗コード |

Mizume は所有権が残る戻り値と代替の解放を資源に宣言し、回復ブロック、再試行、代替呼び出しの分岐を生成した。取得不能側に回復ブロックを移すと、借用検査で拒否した。代替の解放の戻り型を改変した候補はヘッダー検査、所有権が残る値を誤って宣言した候補は保存例で拒否した。三版の各発行で5シンボルと6件の条件を照合し、旧版の条件を保つ依存更新は各一編集だった。 [三版の結果](../measurements/sqlite-close-retry.json)・[資源の宣言](../PROTOCOL.md#c-の資源を範囲内で使う)

Rust の `Drop` と C++ の `unique_ptr` を用いた対照も、実行結果と解放の回数は一致した。対照は成功時に自動解放を解除し、失敗時だけ代替処理へ引き継いだ。既存の rusqlite でも、接続の終了が失敗すると接続とエラーを返し、呼び出し側が再試行できる。今回の対照は C API を直接呼んでおり、成熟したラッパーの導入も含む開発費用は未計測。 [rusqlite の `Connection::close`](https://docs.rs/rusqlite/latest/rusqlite/struct.Connection.html#method.close)

## 再現

macOS arm64 と Apple Clang を使う。上の各研究に記載した LZ4 のインストール先、タグ取得済みの Zstandard と zlib のリポジトリを指定する。

```sh
cargo build --release --locked
python3 -m benchmarks.compatibility.lz4_c_workflow /opt/homebrew/opt/lz4 --from-header
python3 -m benchmarks.compatibility.zstd_resources /path/to/zstd --shared-archive --from-header
python3 -m benchmarks.compatibility.zlib_count_workflow /path/to/zlib --automatic-inheritance --public-counts inherit --from-header
python3 -m benchmarks.compatibility.crc32c_mizume --checkout /path/to/crc32c --compare-exports
python3 -m benchmarks.compatibility.crc32c_pipelines --checkout /path/to/crc32c
MIZUME_NATIVE_TIMEOUT_MS=8000 python3 -m benchmarks.compatibility.sqlite_finalize /path/to/sqlite-amalgamation-zips
MIZUME_NATIVE_TIMEOUT_MS=8000 python3 -m benchmarks.compatibility.sqlite_close_retry /path/to/sqlite-amalgamation-zips
```

SQLite の比較では、`sqlite-amalgamation-3440200.zip`、`sqlite-amalgamation-3450000.zip`、`sqlite-amalgamation-3450100.zip` を指定先に置く。処理系は配布元が公開した `sqlite3.c` の SHA3-256 を照合してからビルドする。データベースと発行物は一時領域で作る。
