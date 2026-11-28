# uriparser の正規化変更と libkml の互換性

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
