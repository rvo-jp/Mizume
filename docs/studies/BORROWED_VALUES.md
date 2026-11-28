# 外部ライブラリの借用から必要なコピーを導く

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
