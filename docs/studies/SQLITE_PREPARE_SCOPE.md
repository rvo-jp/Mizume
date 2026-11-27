# SQLite の共有準備処理とフラグの適用範囲

SQLite 3.20.0 は `sqlite3_prepare_v3` と `sqlite3_prepare16_v3` を追加し、長寿命の文を表す `SQLITE_PREPARE_PERSISTENT` を FTS3・FTS5・R-Tree で使った。同じ処理を利用する入口を見つける作業と、新しい方針をどこへ適用するかの判断を、3.19.3 と3.20.0の公式配布ソースで調べた。 [3.20.0の公開記録](https://www.sqlite.org/releaselog/3_20_0.html)・[準備 API の契約](https://www.sqlite.org/c3ref/prepare.html)

## 共有処理に到達する経路を調べる

同じ設定で Clang の LLVM IR を生成し、直接呼び出しを `sqlite3LockAndPrepare` から逆にたどった。到達する公開関数は旧版11件、追加後13件。新しい二つの入口のほか、`sqlite3_get_table → sqlite3_exec → sqlite3_prepare_v2` の経路や、`sqlite3_step` が再準備する経路を取得できた。利用側が準備関数の名前だけを列挙した場合、こうした経路は別途追跡する必要がある。IR の走査には通常の Clang 出力を使った。 [全経路](../measurements/sqlite-prepare-scope.json)

差分で `sqlite3_prepare_v2` から `sqlite3_prepare_v3` に移った内部関数は9件。3.20.0の配布ソースでは、これらが `SQLITE_PREPARE_PERSISTENT` を渡す。仮想表のコールバックを含む実行経路は、直接呼び出しの一覧だけでは追えない。SQL を実行しながら LLVM の関数カバレッジを取り、FTS3・FTS5・R-Tree の三つの問い合わせから、共通の公開入口 `sqlite3_exec` を通って新しい API が動くことを確認した。この試験で実行した内部関数は9件中5件だった。未実行の関数を調べ、FTS3 の本文を読む問い合わせ、FTS5 の順位付け、FTS5 の索引のマージを足すと、9件すべてに到達した。カバレッジは関数への到達を示し、すべての分岐を網羅したことまでは示さない。

## SQL 結果とメモリ枠の使用を比較する

512バイトの枠を64個持つ接続で、`SELECT 42` の文を保持している間に占める枠を数えた。3.20.0の `prepare_v2` とフラグなしの `prepare_v3` は4枠。UTF-8・UTF-16 とも、`PERSISTENT` を渡した文は0枠だった。全条件で値42を返し、文の破棄後に増えた占有は解消した。

変更の影響を確認するため、3.20.0の UTF-8 `prepare_v2` だけに意図的に同じフラグを付けた。通常の SQL 結果は同じだったが、文が占める枠が4から0になった。`sqlite3_exec` と `sqlite3_get_table` の最大使用も10から2へ変わった。UTF-16 の v2 は4枠のままだった。ここで保護するのは、評価で指定した短寿命の文のリソース方針。公開 ABI や SQL の結果だけを照合する検査では、この差は判定できない。

逆に3.20.0の内部9箇所のフラグを0に戻すと、拡張の実行結果を保ったまま、使用枠のピークが上がった。

| 作成・挿入・検索のワークロード | 3.19.3 | 3.20.0 | 3.20.0で内部9箇所のフラグを0にする |
| --- | ---: | ---: | ---: |
| FTS3 | 64 | 46 | 64 |
| FTS5 | 62 | 44 | 64 |
| R-Tree | 57 | 44 | 57 |

この値は特定の入力・ビルド・接続設定で得たメモリ枠数。実行速度や一般のアプリケーションでの使用量は計測していない。 [版ごとの観測と変更診断](../measurements/sqlite-prepare-scope.json)

## 所有構造からフラグの候補を絞る

3.19.3の Clang IR だけを使い、`sqlite3_prepare_v2` の呼び出し20箇所を調べた。出力ポインタが構造体のフィールドを直接指す場合に加え、局所のポインタからフィールドへの代入や、補助関数と配列を介する経路を追った。構造体自体がスタックにある場合は局所として扱った。公開関数の出力引数は利用側の寿命が分からないので保留し、同じ補助関数にフィールドと局所の両方から出力先が渡る場合も保留した。これらの区別は小さな C 対照でも照合した。解析は配列の添字ごとの内容や分岐順序を区別せず、同じ所有先へ到達し得る経路を候補として扱う。

候補を得てから3.20.0の実際の改訂と照合した。候補10件中8件が一致した。追加候補の2件は `pragmaVtabFilter` と `fts5VocabOpenMethod`。両者も文をカーソルに保持する。見送った候補のうち上流が改訂した1件は `fts5IndexPrepareStmt` だった。この補助関数には、キャッシュ用フィールドに加え、整合性検査で局所の文を作って破棄する経路が入る。採点はこの更新で上流が選んだ適用範囲を基準とした。 [全20件の根拠と採点](../measurements/sqlite-prepare-lifetime.json)

追加候補2件だけにフラグを足した3.20.0もビルドした。同じ問い合わせで両版とも値42を返した。外側の文を準備した時点から最初の結果行を保持する時点までを測ると、メモリ枠からヒープへ確保が移った。ヒープ件数には、その時点で SQLite が把握する未解放の割り当て数の増分を使った。

| 実行するカーソル | 追加のメモリ枠 上流版 → 追加版 | 追加のヒープ割り当て 上流版 → 追加版 |
| --- | ---: | ---: |
| PRAGMA の仮想表 | 6 → 2 | 4 → 8 |
| FTS5 の語彙表 | 13 → 7 | 16 → 22 |

この観測では、フィールドへの保存が同じでも、フラグの選び方で配分が変わる。どちらを選ぶかには、文が再利用される期間と接続内の資源方針が関わる。事例の条件での件数を測定した。実行時間とヒープのバイト数は未測定。 [計測データ](../measurements/sqlite-prepare-lifetime.json)

## 接続の範囲内で文を取得して解放する

SQLite 3.20.0 をリンクし、接続のハンドルを借りて文を取得する公開入口を Mizume、Rust、C++ で作った。共通の C アダプターが `sqlite3_prepare_v3` の出力引数から文のポインタを取り出す。Rust は寿命付きの型と `Drop`、C++ は `unique_ptr` でハンドルを管理した。Mizume では子の取得宣言に親の資源型と引数位置を、取得箇所に有効な親スコープを指定した。Kernel は親と子の型・スコープを検査し、文の `sqlite3_finalize` を接続の `sqlite3_close` より先に生成した。生成したヘッダーは Clang で C アダプターの宣言と照合した。ノードの参照照会では、取得宣言とスコープそれぞれの借用元から、子の宣言や取得箇所を取得できた。

短期利用はフラグ0で一度、再利用は `SQLITE_PREPARE_PERSISTENT` を指定して同じ文を二度実行する。一回の実行が返す SQL の値は42で、測定時に接続のメモリ枠が占有されていれば100を加えた。三方式とも結果は短期142、再利用84。接続を取得できない場合は両入口とも -7 を返した。正常経路では文を破棄した後の占有数と、文・接続の解放結果も確認した。

Mizume は親スコープの欠落、別の関数や子自身のスコープの参照、不正な引数位置を拒否した。短期利用に誤って再利用フラグを適用すると、既存の4件の結果を使う発行検査が変更を拒否し、SPG と発行先を変更しなかった。Rust と C++ の対照でも、同じ誤りで短期利用の値が142から42に変わり、同じ検査ケースで検出できた。 [実測値と診断](../measurements/sqlite-borrowed-prepare.json)

## 同じ文を再利用する利用側の修正を検証する

PHP の PDO_SQLite では、実行に失敗した後に古い結果を返す問題を8.4.27で修正した。その変更で、以前は再利用できた挿入用の文が、成功した実行に続いて重複キーに遭遇すると再利用できなくなった。8.4.28では、SQLite ドライバーのステップ失敗後に共通で `sqlite3_reset` を呼ぶように修正した。PHP の三つの公式配布版をビルドし、同じ SQLite 3.50.1 にリンクして照合した。 [上流の報告と修正](https://github.com/php/php-src/issues/24990)・[8.4.28 の公開記録](https://www.php.net/ChangeLog-8.php#8.4.28)・[SQLite のリセットの仕様](https://www.sqlite.org/c3ref/reset.html)

空の表または既存行1から始め、同じ準備済みの文に整数キーを順番に渡した。各操作の期待結果をキーの集合から計算し、書き込み側が終了した後に別の接続で保存行を確認した。4件の単発操作と、空の表での9件の二連続操作は PHP の三版すべてで合格した。以下の55件は3種類のキーの全三連続入力を二つの初期状態で試し、最初の失敗と成功後の失敗を含む四連続入力を一件加えた。PDO の古い結果は、最初の行を読んだ後に次の実行の引数変換を失敗させ、もう一度読み取って調べた。

| 実装 | 操作結果の不一致 / 55 | 保存行の不一致 / 55 | 引数変換の失敗後に古い行を読めるか |
| --- | ---: | ---: | --- |
| PHP 8.4.26 | 10 | 9 | 読める |
| PHP 8.4.27 | 31 | 19 | 読めない |
| PHP 8.4.28 | 0 | 0 | 読めない |
| rusqlite 0.41.1 の `Statement::execute` | 0 | 0 | 未比較 |
| SQLiteCpp 3.4.0 の `exec` と `tryReset` | 0 | 0 | 未比較 |
| SQLiteCpp から `tryReset` を省いた場合 | 55 | 43 | 未比較 |

空の表に `1, 1, 2` を渡すと、8.4.27では成功、制約違反、`SQLITE_MISUSE` となり、2が保存されなかった。8.4.26と8.4.28はこの入力で2を保存した。あらかじめ1を登録して `1, 2, 2, 3` を渡すと、8.4.26にも回復漏れがあった。rusqlite は API 内でステップの直後にリセットする。SQLiteCpp の対照は同じ文で毎回 `tryReset` を呼び、実行時に失敗していればそのエラーを、実行に成功していればリセットの結果を返した。PHP 8.4.28 の上流テスト二件を三版のバイナリに適用しても、古い結果の検査は8.4.27から、再利用の検査は8.4.28から合格した。 [全測定値](../measurements/sqlite-pdo-recovery.json)・[rusqlite の実装](https://docs.rs/rusqlite/0.41.1/src/rusqlite/statement.rs.html)・[SQLiteCpp 3.4.0 の実装](https://github.com/SRombauts/SQLiteCpp/blob/3.4.0/src/Statement.cpp)

## Mizume の研究に反映する判断

直接呼び出しの探索と、実際に通った経路の確認は、それぞれ成熟した Clang と LLVM の道具で実行できた。構造上の近さからは、長寿命の文だけに方針を適用するという要求や、旧入口のどのリソース使用を維持するかは決まらない。所有構造の分析は候補と保留理由を出すために使う。この実証では、アプリケーションが明示した役割表からフラグと実行回数を設定し、固定した期待値を検査に渡した。Mizume では親子の寿命とネイティブ発行検査を SPG にまとめられた。実際の再利用方針の決定は利用側が担い、文を所有構造に保存して後続の入口から使う場合は、その寿命と解放条件をさらに表現する必要がある。次の比較では、型・登録表・同じ動的検査を使う対照を用意し、役割の登録と後続の方針改訂にかかる作業量を測る。開発コストと実行性能は今回の実証では計測していない。 [現在の資源モデル](../PROTOCOL.md#c-の資源を範囲内で使う)

PDO の結果からは、資源に付ける長寿命の印だけで決まることと、実行失敗後の状態をどう扱うかを区別できる。今回の回復処理は成熟した Rust・C++ のライブラリで短く表現できた。Kernel の次の検証候補は、失敗時の状態と回復後の観測を一度指定すると、同じ状態を共有する公開入口に必要な実行列を自動で適用できる場合に絞る。空の表で二操作だけを組み合わせると、成功・失敗・再開の三段階を見逃す。可否は、既存の CI に同じ保存条件と入力生成を与えたうえで、初回の登録と変更時の調査の両方を含めて判定する。PDO の試験はその採点の根拠で、Mizume による開発費用やランタイム性能の測定は含まない。

## 再現

二つの公式アマルガメーションを取得し、`sqlite-amalgamation-3190300.zip`、`sqlite-amalgamation-3200000.zip` として同じディレクトリに置く。スクリプトは SHA-256 を照合して一時ディレクトリでビルドする。Python 3.10以降、Clang、llvm-profdata、llvm-cov が必要。実測環境は macOS arm64。 [3.19.3](https://www.sqlite.org/2017/sqlite-amalgamation-3190300.zip)・[3.20.0](https://www.sqlite.org/2017/sqlite-amalgamation-3200000.zip)

```sh
python3 -m benchmarks.compatibility.sqlite_prepare_scope /path/to/sqlite-archives
python3 -m benchmarks.compatibility.sqlite_prepare_lifetime /path/to/sqlite-archives
```

上の二つに加え、接続と文の借用を再現するには、macOS または Linux 用の Mizume、Clang、C++20 コンパイラ、Rust Edition 2024 対応の `rustc`、Git が必要。比較には3.20.0のアーカイブを使う。

```sh
cargo build --release --locked
python3 -m benchmarks.compatibility.sqlite_borrowed_prepare /path/to/sqlite-archives
```

PDO の比較には、PHP 8.4.26・8.4.27・8.4.28 の公式配布ソース、SQLite の開発用ファイル、SQLiteCpp 3.4.0 の Git リポジトリ、ロック済み rusqlite の依存が必要。実測は macOS arm64、SQLite 3.50.1。各 PHP を同じ SQLite の `pkg-config` 設定で構成し、次のように CLI をビルドする。スクリプトは CLI の版、全対象の SQLite の版、SQLiteCpp のタグのコミットを照合する。 [公式配布と SHA-256](https://www.php.net/releases/)・[SQLiteCpp 3.4.0](https://github.com/SRombauts/SQLiteCpp/tree/3.4.0)

```sh
export PKG_CONFIG_PATH="/path/to/sqlite/lib/pkgconfig"
./configure --disable-all --enable-cli --disable-cgi --disable-phpdbg --enable-pdo --with-pdo-sqlite
make -j4 sapi/cli/php
```

```sh
python3 -m benchmarks.compatibility.sqlite_pdo_recovery /path/to/sqlite /path/to/SQLiteCpp \
  /path/to/php-8.4.26/sapi/cli/php /path/to/php-8.4.27/sapi/cli/php /path/to/php-8.4.28/sapi/cli/php
```
