# TODO
<!-- authority: agent -->

未完了作業の正本。研究課題は [研究の核となる指針](docs/research/VISION.md#研究の核となる指針) から選ぶ。

## 現在の長期研究目標

Research B で製品判断と実行の裁量を表せる意味論を選び、ネイティブソフトウェアの構築と改訂までつなぐ。Research A で、その情報から導ける作業を Kernel に移し、別セッションに引き継いでも成り立つ範囲を確かめる。2027年春ごろまでに初期版の意味論を左右する前提を調べ、2027年12月ごろを初期版の目安とする。 [初期版で示す成果](docs/research/VISION.md#初期版で示す成果)

## 優先する問い

- [ ] 成果と制約から、Kernel が処理と検査の計画を導けるか。確認済みの値を後続に渡す方式と、選んだ成果から依存をたどる方式を検討する。入力の由来が途切れる例、選ばれない成果に条件が付く例、条件の改訂で既存の判断を引き継ぐ例から、成立に必要な意味論を絞る。 [設計候補](docs/research/RESEARCH.md#成果を指定すると必要な処理と検査が決まるか)
- [ ] 仮説を見分けられる製品要求を選び、実用的なファイル処理 CLI を構造操作で作成・改訂する。Kernel から導けた作業、残る配線や判断、制約違反を止められる条件を説明できる形にする。

## 仮説が成立した後に調べる問い

- [ ] 新しい利用先や独立した複数回の改訂でも、記録した判断を再利用できるか。既存ツールとの定量比較は、差の大きさや適用範囲の判断に必要なときに行う。 [採用基準](docs/research/EVALUATION.md#中長期の採用基準)
  - 公開入口の追加・分割と依存先の変更で、契約と観測をどこまで継承できるか測る。公開名の照合や共通登録表、同じ独立検査を対照に使う。 [SQLx の新しい公開入口](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SQLX_STREAM_TERMINATION.md#モジュールの新しい公開入口を検査に加える)・[cJSON の API 追加](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/CJSON_SORT_POLICY.md)・[CRC32C の共有実装の改訂](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CRC32C_BENCHMARK.md#共有する公開入口の一方だけを改訂する)・[fmt と SQLite の期待値の導出](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FMT_STATE_REVISIONS.md#旧版の出力から改訂対象と期待値を導く)
