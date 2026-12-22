# TODO
<!-- authority: agent -->

未完了作業と優先順位の正本。 [初期版の到達条件](docs/research/VISION.md#初期版で示す成果)・[研究記録](docs/research/RESEARCH.md)

## 現在の長期研究目標

2027年春ごろまでに、初期版の意味論を左右する前提を調べる。

## 独立した研究

- [ ] **A。** 反復適用できる方針を、成熟したRustの共有モジュールと型を使う場合でも、Kernel へ移す価値が残る変更を特定する。処理全体の期限や実行時に取得した証拠を題材に、既存ツール・共有実装が引き受ける範囲と、改訂のたびに残る調査を明確にする。
- [ ] **B。** [正本の候補](docs/research/RESEARCH.md#独立した研究の現在地)について、観測、値の版、資源利用の終了を表す条件を一度記録すると、複数の観測先で再利用できるか調べる。保証に影響する意味と、実行方法として選べる範囲を区別する。

## 最初の統合

- [ ] 回復可能な入力を含む処理で、発行可能な候補の根拠と、現在の選択を再現する根拠を区別する。診断だけに使う観測を成果から外し、不在を根拠にする選択では供給側の版を確認する。新しい候補の追加で同じ発行条件を再利用できる範囲を調べ、既存の全体読取りに加える価値がある場合に統合する。 [確認した保証](docs/research/RESEARCH.md#ネイティブcliで確認した境界)・[候補の根拠](docs/research/RESEARCH.md#妥当な候補と優先される候補の根拠)
- [ ] モジュールが生成した可変長の値を検査側・出力側で共有する方法を比較する。内容を確定する時点と保存領域を解放する時点を区別し、引渡しのたびに値をコピーせずに範囲と寿命を検査できるか確かめる。 [Research B の反例](docs/research/RESEARCH.md#独立した研究の現在地)

## 仮説が成立した後に調べる問い

- [ ] 新しい利用先や独立した複数回の改訂でも、記録した判断を再利用できるか。既存ツールとの定量比較は、差の大きさや適用範囲の判断に必要なときに行う。 [採用基準](docs/research/EVALUATION.md#中長期の採用基準)
  - 公開入口の追加・分割と依存先の変更で、契約と観測をどこまで継承できるか測る。公開名の照合や共通登録表、同じ独立検査を対照に使う。 [SQLx の新しい公開入口](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SQLX_STREAM_TERMINATION.md#モジュールの新しい公開入口を検査に加える)・[cJSON の API 追加](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/CJSON_SORT_POLICY.md)・[CRC32C の共有実装の改訂](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CRC32C_BENCHMARK.md#共有する公開入口の一方だけを改訂する)・[fmt と SQLite の期待値の導出](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FMT_STATE_REVISIONS.md#旧版の出力から改訂対象と期待値を導く)
