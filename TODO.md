# TODO
<!-- authority: agent -->

未完了作業の正本。研究課題は [研究の核となる指針](docs/research/VISION.md#研究の核となる指針) から選ぶ。

## 現在の長期研究目標

Research B で製品判断と実行の裁量を表せる意味論を選び、ネイティブソフトウェアの構築と改訂までつなぐ。Research A で、その情報から導ける作業を Kernel に移し、別セッションに引き継いでも成り立つ範囲を確かめる。2027年春ごろまでに初期版の意味論を左右する前提を調べ、2027年12月ごろを初期版の目安とする。 [初期版で示す成果](docs/research/VISION.md#初期版で示す成果)

## 独立した研究

- [ ] **A。** 型付きの方針が未整備の既存コードで、単純な転送の先で承認済み方針を適用し、入力の意味を変える経路や実行時にしか解決できない取得元を区別する。通常の型変更と参照検索を使っても残る調査・判断を特定し、その負担を移せる場合に試作する。
- [ ] **B。** テキストの正本がない前提から、何をプログラムの正本に置くかを比較する。現行の操作を中心とするSPGと、成果・制約・依存を直接記録して実行順を導く案について、表現力、保証、改訂時の変更範囲を論じる。帳票CLIの入力版、発行可否、失敗時の挙動を、候補の違いが現れる事例に使う。 [Research B の出発点](docs/research/VISION.md#現行の設計選択)

## 最初の統合

- [ ] 集計と明細が共有する一つの保存命令で、選んだ出力の依存から実際の保護先だけを導き、既存の確定処理に渡す。分岐を追加しても手動で保護先を変えずに済むことを確かめる。未使用の入力が欠落する場合、入力が発行の可否だけに影響する場合、保存後の検査で失敗する場合を扱い、依存を確定できないときの診断を設計する。 [現行の境界と設計の判断](docs/research/RESEARCH.md#ネイティブcliで確認した境界)

## 仮説が成立した後に調べる問い

- [ ] 新しい利用先や独立した複数回の改訂でも、記録した判断を再利用できるか。既存ツールとの定量比較は、差の大きさや適用範囲の判断に必要なときに行う。 [採用基準](docs/research/EVALUATION.md#中長期の採用基準)
  - 公開入口の追加・分割と依存先の変更で、契約と観測をどこまで継承できるか測る。公開名の照合や共通登録表、同じ独立検査を対照に使う。 [SQLx の新しい公開入口](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SQLX_STREAM_TERMINATION.md#モジュールの新しい公開入口を検査に加える)・[cJSON の API 追加](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/CJSON_SORT_POLICY.md)・[CRC32C の共有実装の改訂](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CRC32C_BENCHMARK.md#共有する公開入口の一方だけを改訂する)・[fmt と SQLite の期待値の導出](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FMT_STATE_REVISIONS.md#旧版の出力から改訂対象と期待値を導く)
