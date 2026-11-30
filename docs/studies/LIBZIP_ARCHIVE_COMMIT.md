# libzip の保存条件を引き継ぐ
<!-- authority: unknown -->

ZIP を作る利用側では、開く前に空だったファイルを受理するか、項目がない ZIP を残すか、追加した入力が確定時までに変わったらどうするかを決める。これらは `zip_open` と `zip_close` の戻り値および確定先のファイルから照合できる。初回移行と後続の例外が共通の保存方針に関わる候補として、libzip と PHP の ZipArchive を調べた。 [libzip の変更履歴](https://libzip.org/news/)・[PHP の公開 API](https://www.php.net/manual/en/ziparchive.open.php)

## 四版での挙動

公式配布の 1.5.2、1.6.0、1.10.0、1.10.1 を macOS arm64 で静的にビルドし、同じ C ドライバーを各版にリンクした。空の既存ファイルは `ZIP_CREATE` で開いた。空アーカイブの試験は未作成の名前を使った。入力長の試験では、項目一件を持つ ZIP に6バイトのファイルを追加し、確定前に3バイトへ縮めた。Python の `zipfile` で ZIP が残るか、メンバー名と内容が何かを照合した。 [各試行とソースの SHA-256](../measurements/libzip/archive-commit/results.json)

| 観測 | 1.5.2 | 1.6.0 | 1.10.0 | 1.10.1 |
| --- | --- | --- | --- | --- |
| 空の既存ファイルを開く | 受理 | 拒否 | 拒否 | 拒否 |
| 空の ZIP を既定設定で確定する | ファイルなし | ファイルなし | ファイルなし | ファイルなし |
| 空の ZIP を保持するフラグを設定する | 未対応 | 未対応 | 項目0件の ZIP | 項目0件の ZIP |
| 追加したファイルを縮め、長さ `-1` で確定する | 3バイトを追加 | 3バイトを追加 | 長さ不一致 | 長さ不一致 |
| 長さ未確認を明示し、縮めたファイルを確定する | 未対応 | 未対応 | 未対応 | 3バイトを追加 |

1.10.0 と 1.10.1 の長さ不一致では、以前の ZIP の項目を読み直せた。1.10.1 の `ZIP_LENGTH_UNCHECKED` は、変動する入力を最後まで受理する方針を明示できる。 [ファイルを追加する際の長さの仕様](https://libzip.org/documentation/zip_source_file/)

## 実際のラッパーで保存を確認する

PHP の最初の互換修正は、`tempnam()` で作られた 0 バイトのファイルを扱うかどうかをビルド時の libzip 版で決めていた。Debian 向けパッケージで実行時の libzip だけが 1.5.1 から 1.7.3 に更新されると問題が再発し、PHP は実行時の版で判断するように変更した。PHP 8.3 では空 ZIP の保持と入力長の扱いを選択できる。空 ZIP の保持は、既存の C++ 利用側が項目数ゼロの場合だけ別の実装を使っていたことから提案された。 [PHP の当初の修正](https://bugs.php.net/bug.php?id=79296)・[パッケージ利用者の報告](https://github.com/oerdnj/deb.sury.org/issues/1521)・[実行時の判定への変更](https://bugs.php.net/bug.php?id=80648)・[PHP の公開定数](https://www.php.net/manual/en/zip.constants.php)・[空 ZIP の上流提案](https://github.com/nih-at/libzip/issues/350)

libzippp の 6.1、7.0、7.1 を libzip 1.9.2 と 1.10.1 のそれぞれに静的リンクし、八条件ずつ実行した。6.1 の配布時の依存は 1.9.2、7.0 と 7.1 は 1.10.1。交差する組は、ラッパー自身の変更と依存の変更を切り分けるために作った。確定の結果と、独立した ZIP リーダーで読んだ項目を記録した。 [48条件の測定値](../measurements/libzip/archive-commit/libzippp.json)・[libzippp のリリース履歴](https://github.com/ctabin/libzippp/releases)

| 条件 | 観測 |
| --- | --- |
| 空の ZIP | 既定は全6組で成功を返し、ファイルはできなかった。保持フラグを設定できる 1.10.1 の3組では項目0件の ZIP ができた。 |
| 追加した入力が確定前に6バイトから3バイトへ縮む | 1.9.2 の3組は追加に成功した。依存を 1.10.1 にすると、6.1 と7.1はエラーを返し、7.0では異常終了した。後者3組では元の項目だけが残った。1.10.1 で長さ未確認を明示した3組は追加に成功した。 |
| 入力を同じ長さの別内容に書き換える | 全6組で確定に成功し、書き換えた内容を保存した。長さの検査では内容の同一性は保証されない。 |
| 入力登録後に作業ディレクトリを変える | 全6組で、相対パスを渡すと切り替え先にある同名・同サイズのファイルが保存された。登録時に絶対パスを渡すと、もとの内容が保存された。ZIP 内の名前はどちらも同じ。 |

7.0 のエラー通知は、libzip のエラー構造体から得た未設定の文字列ポインターを C++ の文字列に渡していた。7.1 はこの経路で通知側の文字列を使う。長さの厳格化と異常終了の修正は、ラッパーと依存を単独で替えた結果でも区別できた。 [7.1 の修正一覧](https://github.com/ctabin/libzippp/releases/tag/libzippp-v7.1-1.10.1)

## 比較対象としての判定

空 ZIP の保持、縮んだ入力の受理、作業ディレクトリをまたぐ入力の識別について、同じ C++ ラッパーで明示的な設定やパスの渡し方を使う対照を作れた。この範囲は、対応する版と条件を共通のアダプターに登録する方式を基準にする。一つの製品で利用側固有の選択を後続改訂まで保持した三件の変更は、PHP と libzippp の履歴からは確認できなかった。

KDE Ark 26.08.1 の公開ソースでは、追加・削除・コメント・移動・複製の五操作が、確定の `zip_close` を呼んだ後に、開くときの `errcode` を検査していた。削除と移動は確定前に項目削除のイベントも送る。別件では、Ark の遅延読み込みに渡した相対パスが Dolphin 内で作業ディレクトリの変更の影響を受けたと報告されている。今回、Ark 本体は起動せず、公開ソースの確認と、libzippp でパスの挙動を再現した。 [KDE の配布ソース](https://download.kde.org/stable/release-service/26.08.1/src/ark-26.08.1.tar.xz)・[確定失敗の報告](https://bugs.kde.org/show_bug.cgi?id=526851)・[Dolphin 上の報告](https://bugs.kde.org/show_bug.cgi?id=526854)

C++17 の校正では、同じ五操作を小さなドライバーで実装し、一つの共通関数で `zip_close` の結果を判定した。libzip 1.11.4 で通常確定と確定中止を各操作で一回ずつ試した。通常確定の五件では保存内容が期待どおりで、完了通知は各一件だった。中止した五件では、旧 ZIP のバイト列がすべて一致し、完了通知はなかった。Python の ZIP リーダーで項目と内容を判定した。Clang は `[[nodiscard]]` の戻り値を捨てるコードを `-Werror=unused-result` で拒否した。 [10条件の測定値](../measurements/libzip/archive-commit/ark-control.json)・[libzip の確定 API](https://libzip.org/documentation/zip_close/)

この対照で確認した範囲は、五操作の保存内容と模擬通知の対応まで。Ark の UI、呼び出し側での状態管理、後続改訂は調べていない。共通関数とテストで吸収できた範囲は対照の基準にする。公開入口や利用側が変わる改訂で、条件の適用先を見つけ直す手間や通知を誤る経路が残る場合に、継続保守の候補として再評価する。 [対象選定の条件](../benchmarks/API_MIGRATION.md#一度承認した契約を複数の工程で使う)

## 再現

[公式配布](https://libzip.org/news/) の四つの `libzip-<version>.tar.gz` を同じディレクトリに置く。Python、CMake、Clang、zlib が必要。コマンドはソースのハッシュを照合し、一時ディレクトリでビルド・実行して観測を標準出力に返す。

```sh
python3 -m benchmarks.compatibility.libzip.close_contract /path/to/libzip-tarballs
```

C++ ラッパーの試験には、同じ場所に libzip 1.9.2 と 1.10.1、および [libzippp のタグ](https://github.com/ctabin/libzippp/tags) のソースアーカイブを `libzippp-v6.1-1.9.2.tar.gz`、`libzippp-v7.0-1.10.1.tar.gz`、`libzippp-v7.1-1.10.1.tar.gz` の名前で置く。Clang++ と C++17 を使用する。

```sh
python3 -m benchmarks.compatibility.libzip.close_contract /path/to/libzip-tarballs --libzippp
```

五操作の C++ 対照には、Clang++、C++17、`pkg-config` から参照できる libzip 1.10 以降を使う。測定版は 1.11.4。

```sh
python3 -m benchmarks.compatibility.libzip.ark_commit_control
```
