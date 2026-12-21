# TODO
<!-- authority: agent -->

未完了作業の正本。目標と達成条件は [ビジョン](docs/VISION.md) に従う。研究結果と実装済みの機能は [文書一覧](docs/README.md) から辿る。

## 現在の長期研究目標

Research B で実データを扱うファイル処理の能力を広げる。GTFSでは検査・集計・照会に加え、順不同の比較を容量を制限した領域で行い、承認済みの配布ZIPから表だけを検査し、旧版の利用中に切り替えた。同じC++プロセスで両版を照会する静的ライブラリも発行した。バイナリではSTL・PNGを検査して保存でき、WAVEの区間検査、PCMのピーク測定、配置の表示と、指定長またはEOFで確定するモノラル・ステレオ・6チャンネルのWAVE生成に対応した。Parquetの末尾を必要な範囲だけ読み、Sentinel-2の分類器と座標付きGeoTIFFをそれぞれ発行前に独立検査した。 [GTFSの比較](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/UNSORTED_STOP_TIME_DIFF.md)・[CLIでの切替](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/INTERACTIVE_LINE_OUTPUT.md)・[C++からの照会](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/NATIVE_CATALOG_IMAGE.md)・[検査済みバイナリの保存](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/VERIFIED_BINARY_EXPORT.md)・[WAVE](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/WAVE_FRAMING.md)・[範囲読取り](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/POSITIONED_FILE_INPUT.md)・[到達条件](docs/VISION.md#実現の段階)

### P1

- [ ] 配布物に含まれる大きな通常ファイルを、承認した根の下で開いた一つの記述子から範囲読取りする。公開したMizumeの配布物と大きな実ファイルの局所読取りで、長さ・EOF・累積予算・失敗時の出力を照合する。小容量の既定値を保ち、共有のストリームハッシュと併せて採用範囲を決める。 [いまの相対読取り](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/LARGE_RELEASE_ARCHIVES.md#根の寿命と読取り先を構造に保存する)

### P2

- [ ] 同じ履歴で個別の構造編集を特定し直す必要が実際の引き継ぎで発生したら、確定記録の採用を判定する。保存形式の互換性、既定のツール定義量、通常編集と失敗復旧の合計を、Gitの条件付き更新を使う運用と比較する。 [応答消失の観測](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/APPLY_OUTCOMES.md)
- [ ] GNU/Linux arm64でC共有ライブラリの処理時間が利用側の要件を外したら、IFUNCの採用を再評価する。ローダーとCPUの対応範囲、SHA2のない環境、既存ABIを実際の利用先で照合する。単体オブジェクトと静的アーカイブは外部の最終リンク条件を個別に扱う。 [ローダーを使った試作](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/BINARY_LAYOUT.md#cから借りた入力と出力でsha-256を使う)
- [ ] 物理x86_64を配布対象にするとき、ZIPのCRCとSHA-256を実負荷で計測する。エミュレーションは出力と発行条件の照合に使い、ネイティブCPUの時間は物理環境で比較する。 [四環境のCRC](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/BINARY_LAYOUT.md#gnulinuxで命令または表を選ぶ)
- [ ] 優先案件で使う編集・発行・MCP の誤受理、誤拒否、失敗からの再開を修正する。検証済み候補と成果物の対応、公開契約、保存済み SPG の同時変更の検出を維持する。カタログの曖昧さや再検証の費用は、対象の変更で起きた失敗・繰り返しと結び付けて修正する。 [発行の確定条件](docs/ARCHITECTURE.md#保存と発行の確定条件)・[保存内容の照合](docs/PROTOCOL.md#保存内容を照合する費用)
- [ ] 比較時の期限切れを区別する。候補選択の実行段階と終了状態は応答から確認できるようになった。全回帰で応答不足、証明未判定、Cの結果未取得が出た条件を、MCP交換、ソルバー、ネイティブ実行、採点に分けて確認する。比較前にホスト負荷と試験側の上限を校正し、未完了・再試行と候補の振る舞いを別に報告する。 [実行期限](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/NATIVE_DEADLINES.md)

### P3

- [ ] 外部デコーダーにファイル権限を渡せない製品が出たら、索引選択・PNG検査・宛先確定を揃え、gzip展開だけを分離する。権限境界、異常終了、到達範囲、配置と保守の費用を、承認した固定ネイティブ依存と比較する。 [隔離の試作](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/POSITIONED_FILE_INPUT.md#ファイルを直接開けないデコーダー)
- [ ] Research A の反復比較は、第三者が使うネイティブ部品など、公開契約と既存検査を引き継ぐ実際の保守変更から始める。一つの変更で、独立した受け入れ条件を使い、共通宣言・生成器・CI を使うRustと比べる。準備・移行費用を含めても大きな差が残る根拠があれば、独立に採点する変更3件以上を別セッションで引き継ぐ比較へ進み、C++ と別の実案件で再現する。 [複数リリースでの到達条件](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/API_MIGRATION.md#複数リリースで契約を引き継ぐ目標)・[比較を始める条件と指標](docs/EVALUATION.md#中長期の採用基準)
  - 公開入口の追加・分割と依存先の変更で、契約と観測をどこまで継承できるか測る。公開名の照合や共通登録表、同じ独立検査を対照に使う。 [SQLx の新しい公開入口](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SQLX_STREAM_TERMINATION.md#モジュールの新しい公開入口を検査に加える)・[cJSON の API 追加](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/CJSON_SORT_POLICY.md)・[CRC32C の共有実装の改訂](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CRC32C_BENCHMARK.md#共有する公開入口の一方だけを改訂する)・[fmt と SQLite の期待値の導出](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FMT_STATE_REVISIONS.md#旧版の出力から改訂対象と期待値を導く)
- [ ] コンポーネントの由来を使った発行検査は、優先案件の改訂で旧版の条件を通常の照合で追えず、対応付けの修正が繰り返し発生したら進める。再開時は局所IDの再利用と依存の移動・共有を扱い、候補から独立した承認計画を使う。 [試作と残った課題](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/COMPONENT_HISTORY.md#組み立て時の対応表を使う)
- [ ] 長い JSON Lines、短い行の出力、モジュール取り込みを、選んだ製品の入力上限・性能・更新費用が基準を外れた場合に調べる。行番号付けでは Rust より約19%多い CPU 時間が残った。モジュールの追加ノード数は、保存・照会・更新にかかる費用で判定する。対象の運用での費用を測り、意味論の変更と標準モジュールや実行時実装の改善を比較する。 [出力の比較](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/STREAM_TRANSFORMATION.md#固定した出力を行の規則から組み立てる)・[依存読取りの測定](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/BOUNDED_JSON_LINES.md#同じ依存ファイルを組み立て中に一度だけ読む)
- [ ] 型・資源管理、低水準操作・FFI、分岐統合、SPG の保存方式・増分解析の大きな設計変更は、優先案件や次の領域で、現行方式の保証・表現・費用が受け入れを妨げる証拠が得られた時点で着手する。変更の影響が見える実負荷を使い、現行方式と比較する。 [保存の試作](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SPG_STORAGE.md)・[現行の統合条件](docs/BRANCH_MERGE.md#自動統合する条件)
- [ ] Mizume 自身への適用と主要部の Self-Hosting は、日常の変更・配布で能力と費用の両方を検証できる段階で進める。 [実現の段階](docs/VISION.md#実現の段階)
