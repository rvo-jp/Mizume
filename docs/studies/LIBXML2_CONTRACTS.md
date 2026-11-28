# libxml2 更新と利用側の検査の引き継ぎ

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
