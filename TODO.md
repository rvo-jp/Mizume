# TODO
<!-- authority: agent -->

未完了作業と優先順位の正本。 [初期版の到達条件](docs/research/VISION.md#初期版で示す成果)・[研究記録](docs/research/RESEARCH.md)

## 現在の長期研究目標

2027年春ごろまでに、初期版の意味論を左右する前提を調べる。

## 最優先の研究

- [ ] **B。** 保存済みデータと旧版の読取り・更新を残して、稼働時間の精度を変える。値の版、旧版への投影、更新の意味を直接保持する表現と、処理手順を保持する表現を比べる。混在中に新版の精度を失わず、どの更新に追加判断が要るか、旧版へどの条件で切り戻せるかを示す。 [最初の反例](docs/research/RESEARCH.md#保存済みデータと旧版の利用側を残して仕様を変える)
- [ ] **A。** 既存のRustプロジェクトで、複数の利用側に及ぶ契約の改訂を、共有実装・移行ツール・CIを備えた対照と比べる。初回の準備と別セッションでの複数回の改訂を扱い、適用先の探索、証拠の更新、判断のやり直しがどこまで減るかを確かめる。強い対照と同等なら、差が生じる前提を見直す。 [評価方法](docs/research/EVALUATION.md#実用性と総コストを確かめる)

## 最初の統合

- [ ] 採用する表現で、記録の取込みから旧版・新版の利用、改訂、中断後の復帰までを一つの製品で通す。構築と複数回の要求改訂を独立した受け入れ条件で確かめる。帳票の試作で得た入力版・候補の選択・発行の知見は、この検証に該当する箇所で使う。 [帳票CLIで試した意味論](docs/research/RESEARCH.md#帳票cliで試す意味論)

## 仮説が成立した後に調べる問い

- [ ] 新しい利用先や独立した複数回の改訂でも、記録した判断を再利用できるか。既存ツールとの定量比較は、差の大きさや適用範囲の判断に必要なときに行う。 [採用基準](docs/research/EVALUATION.md#中長期の採用基準)
  - 公開入口の追加・分割と依存先の変更で、契約と観測をどこまで継承できるか測る。公開名の照合や共通登録表、同じ独立検査を対照に使う。 [SQLx の新しい公開入口](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SQLX_STREAM_TERMINATION.md#モジュールの新しい公開入口を検査に加える)・[cJSON の API 追加](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/CJSON_SORT_POLICY.md)・[CRC32C の共有実装の改訂](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CRC32C_BENCHMARK.md#共有する公開入口の一方だけを改訂する)・[fmt と SQLite の期待値の導出](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FMT_STATE_REVISIONS.md#旧版の出力から改訂対象と期待値を導く)
