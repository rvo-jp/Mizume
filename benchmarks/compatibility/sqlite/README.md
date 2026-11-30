# SQLite の比較実験
<!-- authority: unknown -->

リポジトリのルートから `python3 -m benchmarks.compatibility.sqlite.<module>` で実行します。必要なバージョンと引数は各報告の再現手順を参照してください。

| 調べること | 報告 |
| --- | --- |
| JSON と JSONB の保存形式 | [状態を持つソフトウェアの継続保守](../../../docs/benchmarks/STATEFUL_MAINTENANCE.md#保存形式を変えると同じ値の型でも意味が分かれる) |
| 共有準備処理、文の寿命、PDO の回復 | [SQLite の共有準備処理とフラグ](../../../docs/studies/SQLITE_PREPARE_SCOPE.md#再現) |
| 解放結果、保存行、C・Rust・C++・.NET の対照 | [C の公開境界と資源の検証](../../../docs/studies/C_HEADER_BINDINGS.md#同じデータ欠落を-microsoftdatasqlite-の配布版で追う) |
| 観測からの整数式構築と回帰修復 | [アフィン式の構築](../../../docs/studies/AFFINE_SYNTHESIS.md) |

実験用の C ソースとヘッダーは利用する Python モジュールの隣にあります。クライアントの対照実装は [ado/](ado/)、[pdo/](pdo/)、[wrappers/](wrappers/) にあります。
