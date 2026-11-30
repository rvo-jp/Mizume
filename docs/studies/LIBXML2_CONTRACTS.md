# libxml2 更新と利用側の検査の引き継ぎ
<!-- authority: unknown -->

## 試験前の登録

libxml2 の変更では、利用側の lxml と R の xml2 が既存の検査や利用方法を実際に更新した。lxml は HTML の改行を検査する入力を変更し、XPath エラーの詳細は許容した。R の xml2 は HTML の改行を吸収する検査に変更し、HTML 書き出し時の固定出力を検査する例を削除した。複数の公開入口にまたがり、旧版のテストを通すだけでは現行の製品方針を説明できない題材として調べる。 [lxml の HTML テスト改訂](https://github.com/lxml/lxml/commit/6928366ae780c52d813a7bfc839ff0ef18f3c989)・[lxml の XPath テスト改訂](https://github.com/lxml/lxml/commit/b1f5d66f1ce4770d63a4ebb169c89e33e8fa9142)・[xml2 の HTML テスト改訂](https://github.com/r-lib/xml2/commit/c3d23eb0e2ffe015d0f0eae822c662ae9c5eb3a4)・[xml2 の出力例の削除](https://github.com/r-lib/xml2/commit/a65771bc98e1bd29aae88468fffe1978bb9f7419)

開始版は [libxml2 2.13.8](https://gitlab.gnome.org/GNOME/libxml2/-/releases/v2.13.8)、中間版は [2.14.6](https://gitlab.gnome.org/GNOME/libxml2/-/releases/v2.14.6)、後続版は [2.15.0](https://gitlab.gnome.org/GNOME/libxml2/-/releases/v2.15.0) とする。lxml の実装は [6.0.2](https://github.com/lxml/lxml/tree/283d02ec8966c0e99f4666dc7bdd936479e97246) に固定し、同じ入力・規則で実行する。後続版の二変更は同じリリースで導入されたため、これだけでは三つのリリースを順に引き継ぐ比較にならない。

| 変更 | 利用側の観測 | 合格判定に必要な区別 |
| --- | --- | --- |
| 2.14 の HTML トークン化 | 改行を含むテキストと、同じノードの HTML 出力 | 改行の表現、文字の内容、末尾テキストを付ける指定 |
| 2.15 の XPath 診断 | 未登録の名前空間の種類とメッセージ | エラーの分類と、後から加わる詳細 |
| 2.15 の圧縮入力 | 正常なローカル gzip ファイルに対する設定ごとの成否 | 明示的に読み込む指定と既定値、通常の非圧縮入力の継続性 |

HTML の固定出力を削除した R の例は、対応する libxml2 の C API も実行し、展開後の出力、文書タイトル、圧縮形式を別に記録する。R 全体での実行結果と同一視しない。テストは固定した小さなローカル入力だけを扱う。

次の段階は、異なる公開入口の保持例を個別に改訂する必要が残るかを先に確認する。既存テスト、出力の正規化、型付きエラー、設定値、複数版を実行する同じ CI をすべて対照に許す。比較を続けるには、これらを使っても残る承認・適用範囲・再検証のコストが、後続変更の実行を通じて減り得る根拠を得ることが必要。既存テストを削除したことだけから、製品要件の回帰とも、Mizume での改善とも判断しない。

## 実測した差と維持できる条件

macOS arm64 で libxslt 1.1.43 と lxml 6.0.2 を固定し、libxml2 を三版に差し替えた。実際に読み込んだ libxml2 の版とビルド時の版は三件とも一致した。圧縮機能が有効なビルドを使った。 [三版の生データ](../measurements/libxml2/consumer-contracts/results.json)

| 観測 | 2.13.8 | 2.14.6 | 2.15.0 |
| --- | --- | --- | --- |
| HTML の要素内部と末尾の改行 | CRLF | LF | LF |
| 未登録の名前空間の XPath エラー分類 | 同じ分類 | 同じ分類 | 同じ分類、メッセージに接頭辞を追加 |
| `decompress=False` でローカル gzip XML を読む | 成功 | 成功 | XML 構文エラー |
| `decompress=True` で同じファイルを読む | 成功 | 成功 | 成功 |
| gzip で書き出した HTML の文字コード指定 | `http-equiv` | `http-equiv` | `meta charset` |

`with_tail` の指定はどの版でも機能した。通常の非圧縮 XML も全版で読み込めた。R の削除された例に対応する C API の出力は、旧二版で当時のテストの期待 HTML と一致した。2.15.0 では文字コード指定の表記が変わった一方、gzip 形式と展開後の文書タイトルは保たれた。ここで gzip を担うのは R の接続に相当する外側の書き出しであり、libxml2 の圧縮**入力**の設定とは独立している。R パッケージ全体の実行は測定範囲外。 [R のファイル接続](https://github.com/r-lib/xml2/blob/fc553e038ea072ccccbbaabcdf756ec7550e41f0/R/paths.R)・[C API の使用箇所](https://github.com/r-lib/xml2/blob/fc553e038ea072ccccbbaabcdf756ec7550e41f0/src/xml2_output.cpp)

旧来の完全一致をそのまま移すと、HTML と XPath の承認可能な改訂を拒否する。全面的に試験を削ると、末尾が消える、エラー種別が変わる、gzip が書かれないといった別の変化も検査対象から外れる。現在の結果からは、改行の正規化、公開のエラー種別、明示設定、出力の構造を個別に検査するところまでは既存の対照で十分に再現できる。構造上の関連から条件を新しい利用側へ自動適用できるか、縮退時にどの条件の承認を依頼するかは、通常の CI を含む比較で問う。

## 再現

対象リポジトリに `libxml2`、`libxslt`、`lxml` の Git チェックアウトを用意する。CMake、Clang、Python 3.13、Cython 3.1.4、setuptools 80.9.0 を使用した。

```sh
python3 -m benchmarks.compatibility.libxml2.consumer_contracts CHECKOUTS
```

ビルドした版と実行時に読み込んだ版を照合する。実行は一時ディレクトリで完結し、標準出力に結果を返す。 [再現コード](../../benchmarks/compatibility/libxml2/consumer_contracts.py)
