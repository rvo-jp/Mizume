# 外部ライブラリの借用から必要なコピーを導く
<!-- authority: agent -->

外部ライブラリから得たバイト列を、取得時点の値として扱う。エージェントは後で必要となる値と結果を指定する。先頭バイトだけ必要なときは、参照が有効な間に先頭を取り出せる。次の行の内容と照合するには、古いバイト列を必要な期間だけ保持する。参照を持ち続ける期間やコピーの位置を処理系で導ければ、利用側の仕様変更で有効期限を調べ直す工程を減らせる。

## SQLite の行をまたぐ

SQLite は現在の行から BLOB の参照を返す。同じステートメントで行を進める、リセットする、解放する、型を変換すると参照を無効にし得る。試作では型変換を安全側に扱い、同じステートメントの参照をすべて終了させ、次の行へ進むまで追加の BLOB 取得も拒否する。別のステートメントを進めるだけの読取りは、元の参照を維持する。BLOB を要求し、空 BLOB は長さ0として扱う。 [SQLite の結果値と有効期限](https://sqlite.org/c3ref/column_blob.html)

参照の発生・無効化・利用を直線的な操作として受け取る試作を作った。計画器は、必要な全入力が揃っていれば純粋な計算を期限の直前に移し、結果だけを持つ。将来の値も必要なら、期限前にコピーし、最後の利用後に解放する。先頭バイトと内容の一致判定は、Mizume の構造操作で作った関数をネイティブオブジェクトとして使う。外部の資源管理と計画器は研究用の実装。

| 16 MiB の BLOB を使った条件 | コピー量 | 同時に保持したコピーの最大量 |
| --- | ---: | ---: |
| 行を進めてから前後の先頭バイトを報告 | 0 | 0 |
| 行を進める前に同じ行の2列の一致を計算できる | 0 | 0 |
| 異なるステートメントの行を比較 | 0 | 0 |
| 同じステートメントの別行と比較 | 16 MiB | 16 MiB |
| 変換、解放またはリセットの後に以前のバイト列と比較 | 16 MiB | 16 MiB |
| 古い2件を同時に保持する | 32 MiB | 32 MiB |
| 二つの比較用コピーを順番に保持し、使い終えたら解放する | 32 MiB | 16 MiB |

9種類を空 BLOB と16 MiBの BLOB で照合した。コピー上限が必要量より1バイト小さい6件、行不足、データ型の不一致を拒否し、結果を出力しなかった。参照取得前の行不足、未知の外部作用、解放済みのステートメント、変換後の型不明にあたる計画4件は生成前に拒否した。C の橋渡し部分を AddressSanitizer と UndefinedBehaviorSanitizer で検査した実行でも一致した。計測の保持量は試作が作ったコピーを数える。SQLite 内部の読取りや変換用メモリは別に発生する。 [全試行](../measurements/sqlite-value-lifetime/results.json)

## 対照と設計判断

同じシステム SQLite 3.51.0 を使う C++ と、`rusqlite` 0.37.0 に、出力と寿命を明示した実装を用意した。初期状態、SQLite の問い合せ、得る結果を揃えた4条件で、コピー量は三方式で一致した。各7回の中央値で、先頭の取得は試作11.76 ms、Rust12.03 ms、C++11.72 ms。同じステートメントの別行の全内容比較は14.45、14.64、14.38 msだった。毎回コピーする C++ の校正では先頭を得るだけでも16 MiB をコピーした。既存ライブラリで寿命を意識した実装に対して、速度の差は確認できなかった。 [rusqlite の行に束縛された参照](https://docs.rs/rusqlite/0.37.0/rusqlite/struct.Row.html#method.get_ref)

試作の確認範囲は、外部操作の無効化条件が既知で、同時利用やコールバックを含まない処理。エージェントによる設定や修正の費用は未測定。外部関数ごとの条件を固定できるか、異なる無効化条件のライブラリへ変更したときにも同じ取得・利用の構造から計画できるかを確かめる。公開 API に含めるには、分岐、ループ、エラー終了での保持量と、外部への結果の順序も検査対象になる。 [明示した制御フローからメモリ操作を挿入する先行研究](https://www.microsoft.com/en-us/research/publication/perceus-garbage-free-reference-counting-with-reuse-2/)

## 再現

ローカル研究ブランチ `research/sqlite-value-lifetime` の `f0b2288` を使う。SQLite の開発用ヘッダーとライブラリを用意する。

```sh
cargo build --release --locked
cargo build --release --locked --manifest-path benchmarks/native/sqlite_borrow_control/Cargo.toml \
  --target-dir target/benchmarks/sqlite-borrow
clang++ -std=c++20 -O3 benchmarks/native/borrowed_values_control.cpp -lsqlite3 \
  -o target/benchmarks/sqlite-borrow/cpp-control
clang++ -std=c++20 -O3 -DMATERIALIZE_PREFIX benchmarks/native/borrowed_values_control.cpp -lsqlite3 \
  -o target/benchmarks/sqlite-borrow/eager-control
python3 -m benchmarks.native.borrowed_values --repetitions 7 \
  --control rust target/benchmarks/sqlite-borrow/release/borrow-control \
  --control cpp target/benchmarks/sqlite-borrow/cpp-control \
  --control eager target/benchmarks/sqlite-borrow/eager-control
python3 -m benchmarks.native.borrowed_values --repetitions 1 --sanitize
```

## 外部ライブラリの変更で必要なコピーを再計算する

SQLite と LMDB で、値を取得して比較する同じ8種類の構造を評価した。SQLite では同じステートメントで次の行へ進むと参照を失う。読取り専用の LMDB ではカーソルを進めた後も、トランザクションが続く間は参照を使える。トランザクションを開き直す操作は参照を無効にする。変換の例は SQLite 固有とした。 [SQLite のライフタイム](https://sqlite.org/c3ref/column_blob.html)・[LMDB 0.9.33 の API 契約](https://github.com/LMDB/lmdb/blob/LMDB_0.9.33/libraries/liblmdb/lmdb.h)

| 同じ構造から導いた最大コピー保持量 | SQLite | 読取り専用 LMDB |
| --- | ---: | ---: |
| 前後の先頭を取得 | 0 | 0 |
| 同じカーソルの別行・別項目を比較 | 16 MiB | 0 |
| 同じカーソルの古い2値を同時に比較 | 32 MiB | 0 |
| リセットして再取得した値と比較 | 16 MiB | 16 MiB |

値は16 MiB 以下とし、外部操作をライブラリごとに一度登録した。コピー用の予算が0の場合、計画器は別行の全内容比較には LMDB が適合し、リセット後に行う比較には適合する候補がないと判定した。先頭バイトの取得には両方を提示した。空の値も検査し、値の上限超過、必要な行の不足、コピー予算の不足を結果の出力前に拒否した。既存の SQLite 条件も再実行した。 [上限判定と全試行](../measurements/lmdb-value-lifetime/results.json)

同じ LMDB を使う Rust と C++ も3種類の結果とコピー量が一致した。レコード比較の中央値は試作5.42、Rust5.53、C++5.42 ms（macOS arm64、各7回）。Rust のカーソルのライフタイムにも、トランザクション内で借用を維持できる条件が現れる。試作の狙いは、依存を変えたときに各利用箇所で寿命とコピー方針を判断し直す作業を Kernel へ移せるかを調べること。データの移行、永続性、同時書込み、トランザクション分離の同等性は対象外。 [Rust の LMDB バインディング](https://github.com/danburkert/lmdb-rs)

### LMDB による再現

ローカル研究ブランチ `research/lmdb-value-lifetime` の `9c10ca5` を使う。[固定したソース](https://codeload.github.com/LMDB/lmdb/tar.gz/refs/tags/LMDB_0.9.33) の SHA-256 は `9c352fa9bdad53d920128ac6a62296f2850c7e29862a610d3a72f5f49a1cd7ea`。展開後の `libraries/liblmdb` で `make liblmdb.a` を実行する。下の `MIZUME_LMDB_DIR` をその絶対パスに設定する。

```sh
cargo build --release --locked
mkdir -p target/benchmarks/lmdb/pc
cat > target/benchmarks/lmdb/pc/liblmdb.pc <<PC
Name: liblmdb
Description: Fixed LMDB used by the three arms
Version: 0.9.33
Libs: -L$MIZUME_LMDB_DIR -llmdb
Cflags: -I$MIZUME_LMDB_DIR
PC
PKG_CONFIG_PATH="$PWD/target/benchmarks/lmdb/pc" cargo build --release --locked \
  --manifest-path benchmarks/native/lmdb_borrow_control/Cargo.toml --target-dir target/benchmarks/lmdb
clang++ -std=c++20 -O3 -I "$MIZUME_LMDB_DIR" benchmarks/native/borrowed_values_lmdb_control.cpp \
  "$MIZUME_LMDB_DIR/liblmdb.a" -pthread -o target/benchmarks/lmdb/cpp-control
python3 -m benchmarks.native.borrowed_values --lmdb "$MIZUME_LMDB_DIR" --repetitions 7 \
  --control rust target/benchmarks/lmdb/release/lmdb-value-control \
  --control cpp target/benchmarks/lmdb/cpp-control
python3 -m benchmarks.native.borrowed_values --lmdb "$MIZUME_LMDB_DIR" --repetitions 1 --sanitize
```

## ループと行番号の条件から保持量を導く

順序付きのバイト列を読み進め、指定した間隔の過去行と、先頭バイトまたは全内容を照合して件数を数える。比較を行う行は周期と位相で指定できる。先頭だけ使う場合は整数を残し、全内容が要る場合は過去行が最後に使われる位置を算出する。保持量の上限は各行の最大サイズと、保持期間が重なる行の数から求める。同じ比較の構造から、コピーを作る SQLite、同じ読み取りトランザクション内で別カーソルから過去行を読み直す SQLite、参照を維持する読取り専用 LMDB を比較した。Kernel に相当する計画器を研究用スクリプトで実装し、比較関数は Mizume の構造操作から生成した。 [SQLite の読み取りトランザクション](https://www.sqlite.org/lang_transaction.html#read_transactions_versus_write_transactions)

| 条件、64行・各1 MiB | SQLite でコピーする量、最大保持量 | SQLite の読み直し、行を進めた回数 | LMDB でコピーする量、行を進めた回数 |
| --- | ---: | ---: | ---: |
| 先頭だけを比較 | 0、0 MiB | 64 | 0 MiB、64 |
| 隣接する全内容を比較 | 63、1 MiB | 127 | 0 MiB、64 |
| 8行に1回、3行前と比較 | 7、1 MiB | 118 | 0 MiB、64 |
| 間隔が異なる2種類の全内容比較 | 40、3 MiB | 182 | 0 MiB、64 |
| 27行前と比較 | 37、27 MiB | 101 | 0 MiB、64 |

読み直しはアプリケーション用のコピーを0にできる。SQLite の複数カーソルは一つの読み取り版を使う。全内容を比較する条件で、コピーも行の読み直しも許さない場合、試した三計画の中では LMDB のみが適合した。既存の SQLite を維持する条件で、アプリ側のコピーを避けるための追加読取りを許す場合は読み直しを選べる。上限はアプリケーションが保持するバイト列と行を進める操作を数える。DB 内部のメモリ、マップされたページ、物理 I/O は含めない。キーとバイト位置を指定して部分読取りする SQLite の別方式もある。 [SQLite の BLOB 部分読取り](https://www.sqlite.org/c3ref/blob_open.html)

独立した値の比較に対し、空 BLOB、長さの違い、欠番、途中までの読取りを含む1,440件のネイティブ実行と、SQL の自己結合・ウィンドウ関数による960件の結果が一致した。C の橋渡しに AddressSanitizer と UndefinedBehaviorSanitizer を入れて同じ検査を通した。許容値より大きい行、行不足、SQLite の型違い、必要なコピー上限に1バイト足りない実行は結果を出す前に失敗した。6種の合成負荷を各7回測った。間隔の異なる2種類の比較では、SQLite のコピー18.1 ms、読み直し33.5 ms、LMDB6.6 ms。SQL の実行時間は同じ入力、同じ全件結果の二方式を記録した。読み取り形式とライブラリが変わるため、言語間の性能差はこの計測から取り出せない。 [全試行](../measurements/borrowed-value-windows/results.json)・[サニタイザー](../measurements/borrowed-value-windows/sanitized.json)

実験は96行以下の読取り専用データと、行番号で決まる比較に限定した。途中の計算値で次の要求が分かれる処理、上限のない入力、データの移行や同時書込みは別の条件になる。再現にはローカル研究ブランチ `research/borrowed-value-windows` の `8d56e7f` を使い、上記の LMDB をビルドする。

```sh
cargo build --release --locked
python3 -m benchmarks.native.borrowed_windows target/release/mizume "$MIZUME_LMDB_DIR"
python3 -m benchmarks.native.borrowed_windows target/release/mizume "$MIZUME_LMDB_DIR" --sanitize --repetitions 1
```

## 行 ID が使える場合に必要なバイトだけを読み直す

SQLite に行 ID を使った部分読取りを加えた。順に読むカーソルは各行の ID・長さ・先頭バイトを保存する。全内容の一致が必要な場合も、長さや先頭が異なればそこで判定できる。残りは同じ読み取りトランザクションの `sqlite3_blob_read` で、最大4 KiBの作業領域に収まるように読み直す。元のバイト列を保持するためのコピーは作らない。行を進める操作の数と、キーによる部分読取りの回数とバイト数は別に数える。 [SQLite の部分読取り](https://www.sqlite.org/c3ref/blob_read.html)

| 条件、64行・各1 MiB | コピーする SQLite | 別カーソルで読み直す SQLite | 行 ID で読み直す SQLite | 読取り専用 LMDB |
| --- | ---: | ---: | ---: | ---: |
| 隣接する全内容を比較 | 18.1 ms | 23.7 ms | 29.8 ms | 8.2 ms |
| 8行に1回、3行前と比較 | 14.5 ms | 22.3 ms | 14.1 ms | 3.4 ms |
| 間隔が異なる二種類の比較 | 16.9 ms | 32.5 ms | 24.6 ms | 6.7 ms |

macOS arm64 で各5回の中央値。SQLite の行 ID を使う方式は、順次に読む操作64回と最大4 KiBの作業領域で、全条件の結果が一致した。隣接の比較では46件の値から計約46 MiB、8行に1回の比較では1件から計約1 MiBを追加で読み直した。216件の小さな入力で空・長さ違い・読み取り区間をまたぐ違いを調べ、バイト単位の独立計算と読み直し回数まで一致した。Sanitizer でも通り、作業領域を必要とする比較で予算を0にした場合と、指定の行数に届かない場合は結果を出さずに失敗した。 [全試行](../measurements/keyed-value-reread/results.json)・[サニタイザー](../measurements/keyed-value-reread/sanitized.json)

順次読取りを一回に制限し、アプリケーションの作業領域を4 KiBに抑える場合、キーでの読取りを許せば SQLite でも全内容を比較できる。行の再取得に使うキーと厳密に同じ読み取り版を確保する必要がある。試作の計画器は、比較する各行が最大サイズの場合の追加読取り上限で判断する。作業領域も追加のキー読取りも使えない条件では、今回の候補では有効な参照を維持する LMDB が適合する。

再現にはローカル研究ブランチ `research/keyed-value-reread` の `e83157a` と上記の LMDB を使う。

```sh
cargo build --release --locked
python3 -m benchmarks.native.borrowed_windows_keyed target/release/mizume "$MIZUME_LMDB_DIR"
python3 -m benchmarks.native.borrowed_windows_keyed target/release/mizume "$MIZUME_LMDB_DIR" --sanitize --repetitions 1
```

## 供給元を閉じた後も外部バッチを保持する

NYC TLCの2025年1月のParquetから、Arrow C Streamで `PULocationID` の二バッチを取得した。各4,096件の整数列をMizumeで走査し、件数と値の順序を反映する指紋を返した。DuckDBで同じ8,192件を照合した。Arrow C++を供給元にしたネイティブクライアントは、Parquetを開いて結果を返すまでPythonを使わない。macOS arm64とDebian arm64で、件数、指紋、終了時の順序が一致した。 [Arrowの寿命契約](https://arrow.apache.org/docs/format/CStreamInterface.html#result-lifetimes)・[入力・成果物・実行記録](../measurements/arrow-batch-lifetime/results.json)

v0.5.0の資源スコープでは、Cアダプターがストリームを先に閉じ、外殻の有効範囲の中で独立した二バッチを読み、個別に解放できた。研究版では、取得呼び出しの間だけ供給元が必要という宣言を固定アーカイブに結び付けた。二回目の取得に成功したときはKernelが親の解放を先に生成し、両バッチを読む前にストリームと親の外殻を解放した。両案は同じアダプターと同じ計算を使い、SPGは166ノードと157ノードだった。 [固定した実装と再現](https://github.com/rvo-jp/Mizume/tree/221539ae0e86c55f164b1e08c094ae7eaea4f7ba/benchmarks/native/arrow_stream_lifetime)

非ゼロのオフセット、NULL、正常な空バッチ、最初・二回目のEOFと取得失敗を含む実行9条件を照合した。取得が失敗したときはまだ有効な親から理由を取り、取得済みバッチと親を各一回解放し、以前の報告を維持した。研究版では解放後の親の借用、親へ依存する子の生存、親を保持したままの反復など7種類の編集を拒否し、保存済みのSPGを保持した。 [独立採点](../measurements/arrow-batch-lifetime/results.json)

現行方式で実データの利用を完結できるため、早期解放の言語拡張は研究枝に固定した。この試作の最小範囲は、親がvoidの解放を持ち、親に至る各ブロックで取得を末尾に置く形。固定アーカイブの選択と実際の外部ABIの寿命契約は利用側が確認する。採用を見直すには、同じ問題が起きる別の利用先、外部アダプターから取り除ける責務、供給元の寿命宣言の承認方法を確認する。

## Arrowの配列を借りて一括で処理する

現行の `c_export` で、Arrow C++が持つint32の値とvalidityのバイト範囲を借り、行数と指紋を返す関数を発行した。C++側が実際のバッファ長を調べ、呼出し中の配列の寿命と不変性を保つ。Mizume側は論理長とビット位置を照合し、NULLの値本体を読まず、借用を呼出しの外へ返さない。NYC TLCの実Parquet列をArrowで読み、DuckDBで独立に復号した結果と照合した。非ゼロの位置とNULLを含む合成配列も使った。macOS arm64とDebian arm64で、二つのSPGをそれぞれ8件の保存条件で発行した。 [固定ソースと再現方法](https://github.com/rvo-jp/Mizume/tree/4f8f60de8b79e12fdc36c3b2144d6d90e2ddf6f6/benchmarks/native/arrow_borrowed_window)

実列65,536行の常駐データをまとめて処理すると、Apple M1でMizumeと直接Cはいずれも約2.50 ns/行、Mizumeから各セルをCで照会する方式は2.52 ns/行だった。65,536行の合成NULL列では順に3.30、2.53、4.02 ns/行で、一括方式がMizumeのセル照会より約18%短かった。全4方式を24通りの順序で実行した集計部分の中央値で、Parquet読取り、バッファの取得と検査は計測外。今回のセル照会では同じバイト範囲と添字をCへ渡し、前節のStreamハンドルを使った経路とはABIが異なる。 [固定したライブラリと全計測](../measurements/arrow-batch-lifetime/borrowed-window.json)

この用途には現行のC公開で足りる。Mizume側が複数の外部資源から直接バイト範囲を取得し、有効期限も管理する実用工程が生じた時に、専用の借用操作を再評価する。

## 外部借用の引数を署名から結び付ける

Mizumeが返す公開署名と作用の情報から、Cで借りる範囲を名前付きで渡す呼出しを生成した。生成時にC公開宣言と照合し、外部コード・ファイル・ストリームを使う関数を候補から除く。実行時は宣言した長さ、非ゼロ長での空ポインタ、書込み先と他の範囲の重複を検査し、同期呼出しから所有する結果だけを返す。実際のメモリ長と有効期間は供給元が保証する。Arrowでは配列の解放前、SQLiteのBLOBでは同じ文を次の行に進める前に呼ぶ。 [生成と再現コード](https://github.com/rvo-jp/Mizume/tree/ff450d5e88e1277098ae48502153697d7faaf977/benchmarks/native/foreign_loan_binding)・[SQLiteのBLOBの有効期間](https://sqlite.org/c3ref/column_blob.html)

Arrowでは二つの入力範囲と集計用領域のある月次Parquetで、同じ発行物と独立したCSVの結果を照合した。生成元とリンクするグラフの引数ID、順序、名前、型、C宣言、作用を確認した。実SQLiteではMBTA二版のIDと名前を同じ行から借り、長さと指紋を照合した。二つの同型引数を意図的に入れ替えると、Cの公開プロトタイプは変わらなかった。旧来の位置指定のC呼出しは再コンパイルに成功しても全20,655行で照合値が変わり、生成し直した名前付き呼出しはすべて一致した。macOS arm64とDebian arm64で実行した。 [発行・照合記録](../measurements/arrow-batch-lifetime/foreign-loan-binding.json)

確認できたのは、同型引数の対応をソース再生成で維持できること。既存バイナリの互換性は別に保護する。借用と配列の解放は外部ライブラリごとの処理に残る。Kernelへ一般的な借用操作を追加する根拠にはせず、C公開を変更する実案件で生成範囲の費用対効果を再評価する。

## 旧クライアントを再ビルドせずに引数順を改訂する

実MBTAカタログを読むCクライアントを一度だけビルドした。承認済みのSPGから引数のIDを取り、旧シンボルが従来の順序で受け取って新しい実装へ転送する関数を構造操作で生成した。新版の順序を使う別シンボルを追加し、既に評価済みの変数を読むSPG内の呼出しも一件更新した。四つの保存条件を一回の発行操作で検査した。 [固定した操作と再現方法](https://github.com/rvo-jp/Mizume/tree/86976bfc355df42f9a475ee9b7358b16454ceb03/benchmarks/native/linked_c_argument_migration)

誤った転送もC宣言上は同じ型だった。三つの旧版実行例が発行を拒否し、確定済みのグラフと旧共有ライブラリは変わらなかった。確定後に現在のリビジョンと旧版の内容ハッシュを指定した発行も、`stale_snapshot` で成果物の生成前に拒否された。正しい新版を旧パスに配置し、ハッシュが同じ旧クライアントを再起動すると、macOS arm64とDebian arm64で二版の20,655行すべての照合値が一致した。新版用の入口と改訂したSPG内の呼出しも検査した。 [発行・再実行記録](../measurements/arrow-batch-lifetime/linked-c-argument-migration.json)

同型の読み取り専用バイト引数と、実行時の解決先を確認した共有ライブラリを対象とした。既存のKernel操作で移行できるため、専用の一括移行操作は追加しない。実装の引数順を変更する必要がない場合は、旧関数を使い続けて別順序の入口だけ追加する方法も使える。実際の保守案件で同種の変更が繰り返し生じれば、利用側の確認と導入・変更費用を含めて比較する。
