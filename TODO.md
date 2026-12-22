# TODO
<!-- authority: agent -->

未完了作業と優先順位の正本。 [初期版の到達条件](docs/research/VISION.md#初期版で示す成果)・[研究記録](docs/research/RESEARCH.md)

## 現在の長期研究目標

2027年春ごろまでに、初期版の意味論を左右する前提を調べる。

## 独立した研究

- [ ] **A。** 反復適用できる方針を、成熟したRustの共有モジュールと型を使う場合でも、Kernel へ移す価値が残る変更を特定する。処理全体の期限や実行時に取得した証拠を題材に、既存ツール・共有実装が引き受ける範囲と、改訂のたびに残る調査を明確にする。
- [ ] **B。** [正本の候補](docs/research/RESEARCH.md#独立した研究の現在地)について、観測、値の版、資源利用の終了を表す条件を一度記録すると、複数の観測先で再利用できるか調べる。保証に影響する意味と、実行方法として選べる範囲を区別する。

## 最初の統合

- [ ] 候補の発行を許す証拠と、発行時点でその候補が選ばれる証拠を区別する。診断だけに使う観測を成果から外し、供給側が観測の照合と発行を一緒に確定できる範囲を試す。新たな候補の追加・改訂で同じ条件を再利用できるか、観測時点だけの保証でも足りる場合と比較する。 [候補の根拠](docs/research/RESEARCH.md#妥当な候補と優先される候補の根拠)・[取得と発行の間の反例](docs/research/RESEARCH.md#取得の失敗を区別して代替結果を出す)
- [ ] メモリに載らない候補を複数扱い、条件で選んだ候補を発行できる表現を比較する。メモリ上の所有値で確認した選択を起点に、保持した完成物と、同じ入力版から再生成する計画の適用範囲を確かめる。複数の成果を一つの版として読ませる条件と、発行後の通知や確認に要る条件も調べる。 [現行の候補と複数成果の境界](docs/research/RESEARCH.md#大きい成果と複数の成果をまとめる条件)

## 仮説が成立した後に調べる問い

- [ ] 新しい利用先や独立した複数回の改訂でも、記録した判断を再利用できるか。既存ツールとの定量比較は、差の大きさや適用範囲の判断に必要なときに行う。 [採用基準](docs/research/EVALUATION.md#中長期の採用基準)
  - 公開入口の追加・分割と依存先の変更で、契約と観測をどこまで継承できるか測る。公開名の照合や共通登録表、同じ独立検査を対照に使う。 [SQLx の新しい公開入口](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SQLX_STREAM_TERMINATION.md#モジュールの新しい公開入口を検査に加える)・[cJSON の API 追加](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/CJSON_SORT_POLICY.md)・[CRC32C の共有実装の改訂](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CRC32C_BENCHMARK.md#共有する公開入口の一方だけを改訂する)・[fmt と SQLite の期待値の導出](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FMT_STATE_REVISIONS.md#旧版の出力から改訂対象と期待値を導く)
