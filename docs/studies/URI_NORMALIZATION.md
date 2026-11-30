# uriparser の正規化変更と libkml の互換性
<!-- authority: unknown -->

## 試験前の登録

候補は、既存の C API の正規化処理が変わっても、利用側が区別したい結果を Kernel が引き継げるかを検証するために選んだ。uriparser の公開 API を libkml の C++ URI ラッパーが呼ぶ。Parse、Normalize、ToString とホスト・ポート照会を、利用側のコードを変更せずに比較できる。まず上流の変更と利用側で観測できる振る舞いを照合する。 [uriparser の履歴](https://github.com/uriparser/uriparser/blob/uriparser-1.0.0/ChangeLog)・[libkml の利用側](https://github.com/libkml/libkml/blob/916a801ed3143ab82c07ec108bad271aa441da16/src/kml/base/uri_parser.cc)

| 順序 | 固定した上流の変更 | 仮説 |
| --- | --- | --- |
| 0 | [0.9.8](https://github.com/uriparser/uriparser/tree/bfe94f6e54d0abb5afa7bb0411940b7242cb835a) | 基準の入出力と既存の利用側テストの期待値を得る |
| 1 | [ホストのパーセント符号化](https://github.com/uriparser/uriparser/commit/e4774a2bf69c01c3b371f6a5d5f0c0c23577c38d) | 正規化はホストのエスケープの16進文字を大文字にする |
| 2 | [ポートの先頭ゼロ](https://github.com/uriparser/uriparser/commit/c8778b23ee0193df887ace7abf8a5d608b2804fd) | 正規化してから文字列にするとポートの先頭ゼロが落ちる |
| 3 | [相対パスの先頭要素](https://github.com/uriparser/uriparser/commit/08df3b20b23f0ba9b94a7d31e8b7037065eeaf2e) | 正規化後の再解析で、先頭の空のパス要素をホストとして扱わない |

二つの通常ケースと五つの差分候補を固定し、元の文字列・正規化した文字列・再解析結果でホストとポートを記録する。既存対照は libkml の `TestBasicNormalize` と同じ入力・期待値を、実際のラッパーで照合する。1.0.0 のタグでも最終段階の結果を確認する。測定は URI をネットワークへ送らず、ローカルで完結する。 [libkml の既存試験](https://github.com/libkml/libkml/blob/916a801ed3143ab82c07ec108bad271aa441da16/tests/kml/base/uri_parser_test.cc)・[再現コード](../../benchmarks/compatibility/uriparser/normalization_history.py)

次の比較に進む条件は、実際の利用側を通る観測が複数の変更で異なり、その適用範囲を再判定する仕事が既存の利用側試験や少数の呼び出し方針を再利用した後にも残ること。比較に進む場合は、元の契約を保持する利用側と仕様改訂を認める利用側を公開履歴で確認し、導入費と後続改訂を測る。履歴から確認できない利用側の製品要求は、仮説の検討にだけ使う。製品における段階更新の改善は別に判定する。

## 観測と比較を続ける条件

macOS arm64 の Apple Clang 21.0.0 で uriparser を静的ライブラリにし、同じ libkml の URI ラッパーと公開関数 `kmlengine::NormalizeUri` をリンクした。8 入力について全 5 版で、ラッパーと公開関数が同じ正規化結果を返すことを確認した。独立対照には、既存の `TestBasicNormalize` と `TestNormalizeUri` の入力と期待値を使った。両方とも全版で同じ結果だった。ここで実行したのはこの二つの既存例と追加の観測であり、libkml 全体のテストや実際の KML 文書を使った処理は別途検証が必要。 [実測した入出力](../measurements/uriparser/normalization-history/results.json)・[利用側の公開関数の既存試験](https://github.com/libkml/libkml/blob/916a801ed3143ab82c07ec108bad271aa441da16/tests/kml/engine/kml_uri_test.cc)

| 観測対象 | 変更直前の段階 | 対応する変更以降 |
| --- | --- | --- |
| パーセント符号化されたホスト | `%c3%a9.example` | `%C3%A9.example` |
| 明示されたポート | `00080` | `80` |
| `.//folder/doc.kml` の正規化結果 | `/folder/doc.kml` | `.//folder/doc.kml` |
| `/.//folder/doc.kml` の正規化結果 | `//folder/doc.kml` | `/.//folder/doc.kml` |
| その絶対パスを再解析したときのホスト | `folder` | ホストなし |

正規化前の文字列は全版で入力と一致した。相対パスの変更が入った版と 1.0.0 では、記録した全入力と全観測が一致した。旧版の絶対パスでホストが現れたのは、正規化した文字列を再解析した段階だった。

C++ 対照では、1.0.0 と同じ libkml のコードを使い、正規化を呼ぶ一箇所だけをマスク付きの `uriNormalizeSyntaxExA` に変えた。ホストとポートをマスクから外すと、両方を含む入力でも 0.9.8 の表記を保持した。ポートだけを除けば、新しいホスト表記と古いポート表記も組み合わせられた。パスを一律に除くと、既存試験の通常のドットセグメントまで残って不合格になった。 [正規化マスクの定義](https://github.com/uriparser/uriparser/blob/04d8b8df5e0c6bf6c06e472540c015943a613bd2/include/uriparser/UriBase.h)

同じ公開境界に一つの既存 API のマスクを設定すれば、観測したホストとポートの表記を引き継げる。パスについては、実際の利用者が旧版の再解釈を契約として保持したいという証拠は得られていない。公開履歴から、利用者ごとに異なる仕様を導入・維持する必要も確認できていない。この組を開発費や回帰率のエージェント比較には進めず、既存試験が通っても利用者が観測できる差が残る候補として記録する。

## 再現

CMake・Clang・Python 3 を用意し、uriparser の履歴と libkml、Boost の四つのヘッダーモジュールを取得する。ビルドにはスクリプトの固定コミットを使う。uriparser の作業コピーには中間版三つのコミットも必要になる。

```sh
git clone https://github.com/uriparser/uriparser.git URIPARSER
git clone https://github.com/libkml/libkml.git LIBKML
for module in smart_ptr config assert core; do
  git clone --depth 1 --branch boost-1.86.0 "https://github.com/boostorg/${module}.git" "BOOST/${module}"
done
python3 -m benchmarks.compatibility.uriparser.normalization_history URIPARSER LIBKML BOOST
```
