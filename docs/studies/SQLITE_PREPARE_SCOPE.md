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

## Mizume の研究に反映する判断

直接呼び出しの探索と、実際に通った経路の確認は、それぞれ成熟した Clang と LLVM の道具で実行できた。構造上の近さからは、長寿命の文だけに方針を適用するという要求や、旧入口のどのリソース使用を維持するかは決まらない。変更範囲を調べる費用を減らすには、文の役割を構築と検査で共有できるかを調べる。次の仮説は、呼び出しをまたいで再利用する文を所有構造から特定し、その文だけにフラグを供給できるというもの。公開 API が利用側へ文を返すだけの経路も採点に含め、寿命の判断が足りない場合を区別する。対照にも役割別の型や登録表と、同じ静的・動的検査を認める。

## 再現

二つの公式アマルガメーションを取得し、`sqlite-amalgamation-3190300.zip`、`sqlite-amalgamation-3200000.zip` として同じディレクトリに置く。スクリプトは SHA-256 を照合して一時ディレクトリでビルドする。Python 3.10以降、Clang、llvm-profdata、llvm-cov が必要。実測環境は macOS arm64。 [3.19.3](https://www.sqlite.org/2017/sqlite-amalgamation-3190300.zip)・[3.20.0](https://www.sqlite.org/2017/sqlite-amalgamation-3200000.zip)

```sh
python3 -m benchmarks.compatibility.sqlite_prepare_scope /path/to/sqlite-archives
```
