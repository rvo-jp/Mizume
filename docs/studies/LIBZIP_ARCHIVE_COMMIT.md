# libzip の保存条件を引き継ぐ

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

## 比較対象としての判定

PHP では、1.6.0 の変更で `tempnam()` の空ファイルを作成先にする利用が失敗し、PHP 側で互換対応を入れた。PHP 8.3 は、空の ZIP を残す設定と長さの扱いを公開定数として追加した。古い既定動作と新しい選択が実利用側に現れたことを確認できる。 [PHP の互換対応](https://bugs.php.net/bug.php?id=79296)・[公開定数](https://www.php.net/manual/en/zip.constants.php)

継続保守で測るには、同じ製品で利用側ごとに許される扱いが分かれ、後続改訂まで判断を引き継ぐ事例が要る。現時点では、生成した入力に対する上流の挙動と PHP の公開 API を照合した段階。次に、Rust・C++ 側にも共通のアーカイブ作成ラッパーと同じ ZIP 検査を与え、共通化した後に複数の呼び出し元で個別に残る判断があるかを確かめる。 [対象選定の条件](../benchmarks/API_MIGRATION.md#一度承認した契約を複数の工程で使う)

## 再現

[公式配布](https://libzip.org/news/) の四つの `libzip-<version>.tar.gz` を同じディレクトリに置く。Python、CMake、Clang、zlib が必要。コマンドはソースのハッシュを照合し、一時ディレクトリでビルド・実行して観測を標準出力に返す。

```sh
python3 -m benchmarks.compatibility.libzip.close_contract /path/to/libzip-tarballs
```
