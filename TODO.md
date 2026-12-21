# TODO
<!-- authority: agent -->

未完了作業の正本。研究課題は [研究の核となる指針](docs/research/VISION.md#研究の核となる指針) から選ぶ。

## 現在の長期研究目標

Research B で製品判断と実行の裁量を表せる意味論を選び、ネイティブソフトウェアの構築と改訂までつなぐ。Research A で、その情報から導ける作業を Kernel に移し、別セッションに引き継いでも成り立つ範囲を確かめる。2027年春ごろまでに初期版の意味論を左右する前提を調べ、2027年12月ごろを初期版の目安とする。 [初期版で示す成果](docs/research/VISION.md#初期版で示す成果)

## 独立した研究

- [ ] **A。** 解決済みの関数から実際の取得元まで追える範囲で、承認の再利用を試す。未使用の宣言追加では再承認を省き、取得元の変更・未解決の依存では保留する。Rustで既に使える共通の型や変換で解ける範囲を確認する。
- [ ] **B。** 権限者が一度捕捉した不変入力を、同じ入力版を選ぶ複数の処理で使えるか確かめる。利用前の検査、取得元への物理アクセス、成果の確定を区別し、保持するデータ量と版照合の費用を説明する。 [両研究の現在地](docs/research/RESEARCH.md#独立した研究の現在地)

## 最初の統合

- [ ] 一つのファイル処理CLIで、承認対象からコードの依存先と実行時に使う入力版をどこまで追えるか確認する。要求の記録、構造的な改訂、独立した検証、ネイティブ成果物の生成までを通し、現行版から残す責務と置き換える範囲を決める。 [研究と統合](docs/guide/DEVELOPMENT.md#研究と統合)

## 仮説が成立した後に調べる問い

- [ ] 新しい利用先や独立した複数回の改訂でも、記録した判断を再利用できるか。既存ツールとの定量比較は、差の大きさや適用範囲の判断に必要なときに行う。 [採用基準](docs/research/EVALUATION.md#中長期の採用基準)
  - 公開入口の追加・分割と依存先の変更で、契約と観測をどこまで継承できるか測る。公開名の照合や共通登録表、同じ独立検査を対照に使う。 [SQLx の新しい公開入口](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SQLX_STREAM_TERMINATION.md#モジュールの新しい公開入口を検査に加える)・[cJSON の API 追加](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/CJSON_SORT_POLICY.md)・[CRC32C の共有実装の改訂](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CRC32C_BENCHMARK.md#共有する公開入口の一方だけを改訂する)・[fmt と SQLite の期待値の導出](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FMT_STATE_REVISIONS.md#旧版の出力から改訂対象と期待値を導く)
