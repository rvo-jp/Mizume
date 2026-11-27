# Mizume の文書

初めて試す場合は [ビルドとデモ](../README.md#再現) を参照してください。追加の [構造操作の再生例](../examples/README.md) と [未完了の作業](../TODO.md) もあります。

処理系の実装は [`src/`](../src/)、Rust の統合テストは [`tests/session/`](../tests/session/) にあります。 [`examples/`](../examples/) は構造操作の再生例、 [`benchmarks/`](../benchmarks/) は比較・採点・回帰テスト用のコードです。設計文書と再現手順、保存済みの測定結果はこのディレクトリから辿れます。

## 現行の設計と利用手順

| 文書 | 内容 |
| --- | --- |
| [ビジョン](VISION.md) | 主要利用者、Kernel への責務移管、採用の成功基準 |
| [アーキテクチャ](ARCHITECTURE.md) | エージェント、Kernel、SPG、検証、コード生成の責務 |
| [SPG と構造編集](DESIGN.md) | 型、Hole、要求と受け入れ条件、永続化、ネイティブ生成 |
| [エージェント接続](AGENT_INTEGRATION.md) | Codex CLI と Claude Code の MCP 接続と操作 |
| [構造操作プロトコル](PROTOCOL.md) | JSON Lines の操作、応答、診断 |
| [SPG ノード](NODES.md) | ノードの種類とフィールド |
| [Git の枝の統合](BRANCH_MERGE.md) | 構造差分の自動統合、競合、保護契約 |
| [既存プロジェクトの設定更新](MIGRATION.md) | 実行ファイル、既存プロジェクト、接続設定、Git |

## 評価方針と比較ベンチマーク

[評価方針](EVALUATION.md) は対照方式、計測指標、反復比較の開始条件を定めます。[ベンチマークの実行手順](../benchmarks/README.md) と各報告から、採点コード、試行結果、再現コマンドを参照できます。

- **API 変更と回帰修復** [API 照会の情報量と表示形式](benchmarks/API_PRESENTATION.md)、[公開 API 移行](benchmarks/API_MIGRATION.md)、[変更レビュー](benchmarks/CHANGE_REVIEW.md)、[Git 履歴からの回帰修復](benchmarks/HISTORY_RECOVERY.md)、[修復と累積入力](benchmarks/REPAIR_ROUNDS.md)
- **既存ソフトウェアの継続保守** [XXH32](benchmarks/INTEGRATED_MAINTENANCE.md)、[CRC32C](benchmarks/CRC32C_BENCHMARK.md)、[状態を持つ処理の移行](benchmarks/STATEFUL_MAINTENANCE.md)
- **ファイル処理 CLI** [TSV 集計](benchmarks/TSV_BENCHMARK.md)、[16 進デコーダー](benchmarks/HEX_BENCHMARK.md)、[ランレングス展開](benchmarks/RLE_BENCHMARK.md)、[バイト頻度表](benchmarks/HISTOGRAM_BENCHMARK.md)、[長さ付きレコード抽出](benchmarks/FRAME_BENCHMARK.md)

[計測データ](measurements/) には、各報告が参照する試行ログ、採点結果、再検証用のソースや SPG を保存しています。

## 先行技術と個別の研究事例

[先行技術と設計判断](RESEARCH.md) は、論文や既存ツールと Mizume の設計との対応を扱います。以下の事例では、実際の変更から自動化できる範囲を調べ、既存ツールでも削減できる工程と残る判断を整理しています。

- **Unicode とライブラリ互換性** [Unicode の規則更新](studies/UNICODE_MAINTENANCE.md)、[LZ4 の部分展開](studies/LZ4_COMPATIBILITY.md)、[simdutf の詳細 API](studies/SIMDUTF_OBSERVATIONS.md)、[zlib の入出力長](studies/ZLIB_COUNTS.md)、[Zstandard の資源管理](studies/ZSTD_RESOURCES.md)、[TurboJPEG の圧縮モードと画像ヘッダー](studies/TURBOJPEG_MODE_STATE.md)、[C ヘッダーからの宣言生成](studies/C_HEADER_BINDINGS.md)、[SQLite の共有準備処理とフラグ](studies/SQLITE_PREPARE_SCOPE.md)、[SQLx の結果ストリーム](studies/SQLX_STREAM_TERMINATION.md)、[ffprobe の公開出力と時間長](studies/FFPROBE_DURATION.md)、[Parquet の列順と検索](studies/PARQUET_ORDER.md)、[jq の既存テストと発行条件](studies/JQ_EXISTING_TESTS.md)、[cJSON のソート契約](studies/CJSON_SORT_POLICY.md)、[fmt の出力条件の段階的な改訂](studies/FMT_STATE_REVISIONS.md)
- **設定や引数が変更に与える影響** [引数の位置](studies/ARGUMENT_ORIGIN.md)、[設定の有効範囲](studies/CONFIGURATION_SCOPE.md)、[設定値の由来](studies/VALUE_PROVENANCE.md)、[出力幅の定義](studies/DERIVED_OUTPUT_WIDTH.md)、[200か所の引数をレコードにまとめる](studies/QOI_PARAMETER_MIGRATION.md)、[通信の接続期限と読み取り期限](studies/NETWORK_TIMEOUT_POLICY.md)
- **型と実行経路** [入力の保持制約で畳み込みの方式を選ぶ](studies/FILE_FOLD_SCHEDULE.md)、[製品判断を保留したまま発行する](studies/DEFERRED_RELEASE.md)、[全入力に対する戻り値の互換性](studies/SCALAR_COMPATIBILITY.md)、[承認した出力条件の検証](studies/RESULT_POSTCONDITIONS.md)、[保存例からの整数式構築](studies/AFFINE_SYNTHESIS.md)、[クロック API の移行](studies/CLOCK_DISPATCH.md)、[クロック変更の統合](studies/CLOCK_INTEGRATION.md)、[型によるフォーマッターの選択](studies/FORMATTER_DISPATCH.md)、[fmt の範囲表示](studies/FMT_RANGE_HISTORY.md)、[fmt の出力例による修復](studies/FMT_REPAIR.md)
- **Git の変更を再利用する方法** [文字列複製の一括変更](studies/GIT_CHANGE_RULE.md)、[旧版からの変更箇所と互換条件](studies/GIT_PACKET_BOUNDARY.md)、[push の利用側契約](studies/GIT_REPORT_CONTRACT.md)
- **bat のページャー設定** [ヘルプの別名による修正](studies/PAGING_MAINTENANCE.md)、[旧実行ファイルからの契約抽出](studies/PAGING_CONTRACT_TRANSFER.md)、[上流の変更との統合](studies/PAGING_INTEGRATION.md)
- **保守で使う証拠** [エージェントの探索費用](studies/MAINTENANCE_TRACES.md)、[変更位置への判断の保存](studies/MAINTENANCE_ANCHORS.md)、[依頼例からの検査条件と修正位置](studies/MAINTENANCE_ISSUE_CHECKS.md)
- **検証環境** [ホストの遅延とネイティブ試験の期限](studies/NATIVE_DEADLINES.md)、[出力バイト検証器の自己適用](studies/FIXTURE_DIFFERENCE.md)
