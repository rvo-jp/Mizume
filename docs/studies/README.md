# 研究事例

各事例に仮説、対照、観測、実装に反映した判断を記録しています。[評価方針](../EVALUATION.md) は共通の判定方法、[先行技術と設計判断](../RESEARCH.md) は参照した研究やツールを扱います。

## 実装の導出と発行

- [GTFS の運行日例外を取込前に検査する](GTFS_CALENDAR_INGEST.md)
- [二つの停車時刻表を一走査で比較する](GTFS_STOP_TIME_DIFF.md)
- [順不同の停車時刻表を検査済みの射影から比較する](UNSORTED_STOP_TIME_DIFF.md)
- [同じ入力を借りた値を一回の解析から共有する](ROW_BOUND_COLUMNS.md)
- [別のファイルを読む間に行のキーを所有する](OWNED_ROW_INDEX.md)
- [入力を開いたまま完全な応答を返す](INTERACTIVE_LINE_OUTPUT.md)
- [同じC++プロセスで旧版と新版の停留所カタログを使う](NATIVE_CATALOG_IMAGE.md)
- [大きなファイルから必要な範囲だけを読む](POSITIONED_FILE_INPUT.md)
- [衛星画像の一部を取得し、検査済みのGeoTIFFを配置する](RASTER_PUBLICATION.md)
- [固定幅の入力をまとめて検査する](PACKED_READS.md)
- [コンポーネントから発行時の旧版検査を再現する](COMPONENT_HISTORY.md)
- [入力の保持制約に応じた畳み込み](FILE_FOLD_SCHEDULE.md)
- [CSV 統計の型を表示と後続処理に引き継ぐ](QSV_STATS_CONTRACT.md)
- [CSV の行数と末尾の位置を同じ規則から導く](CSV_RECORD_CONTRACT.md)
- [UTF-8 の検査と観測値を一つのレポートから導く](UTF8_REPORT.md)
- [JSON Lines の行借用と範囲走査](BOUNDED_JSON_LINES.md)
- [状態を持つファイル変換の合成](STREAM_TRANSFORMATION.md)
- [ファイルからキー別の件数を集計する](BOUNDED_KEY_AGGREGATION.md)
- [バイナリSTLを固定幅の借用で読みながら検査する](BINARY_STL_VALIDATION.md)
- [検査したバイナリと公開するバイナリを一致させる](VERIFIED_BINARY_EXPORT.md)
- [PCM WAVEのバイナリ区間を処理する](WAVE_FRAMING.md)
- [バイナリの固定領域と読み終えてから決まる値](BINARY_LAYOUT.md)
- [PNGのCRCを承認済みネイティブ実装へ変換する](PNG_CRC_LOWERING.md)
- [製品判断を保留したまま発行する](DEFERRED_RELEASE.md)
- [依存する候補をまとめた検査](FACTORED_RELEASE.md)
- [保存例からのアフィン式の構築](AFFINE_SYNTHESIS.md)
- [承認済みの振る舞いから複数の整数を決める](INTEGER_HOLE_SYNTHESIS.md)
- [クロック API の移行で動作を保持する](CLOCK_DISPATCH.md)
- [型からフォーマッターを選ぶ](FORMATTER_DISPATCH.md)
- [公開関数の戻り値の全入力互換性](SCALAR_COMPATIBILITY.md)
- [承認した出力条件の検証](RESULT_POSTCONDITIONS.md)
- [ネイティブ試験の期限とホストの遅延](NATIVE_DEADLINES.md)
- [出力バイト検証器の自己適用](FIXTURE_DIFFERENCE.md)

## 処理系と保存

- [SPG の保存と発行の試作](SPG_STORAGE.md)
- [構造編集の確定応答を取り戻す](APPLY_OUTCOMES.md)

## 変更の伝播と統合

- [引数の位置と利用者の指定](ARGUMENT_ORIGIN.md)
- [設定の有効範囲](CONFIGURATION_SCOPE.md)
- [設定値の由来から調べる変更範囲](VALUE_PROVENANCE.md)
- [出力幅の定義を共有する](DERIVED_OUTPUT_WIDTH.md)
- [接続と読み取りの期限を伝播する](NETWORK_TIMEOUT_POLICY.md)
- [QOI の公開引数をレコードにまとめる](QOI_PARAMETER_MIGRATION.md)
- [クロック API の変更を統合する](CLOCK_INTEGRATION.md)

## 既存の公開境界と互換性

- [Unicode の規則更新](UNICODE_MAINTENANCE.md)
- [LZ4 の部分展開](LZ4_COMPATIBILITY.md)
- [uriparser の正規化変更と libkml の互換性](URI_NORMALIZATION.md)
- [libxml2 更新と利用側の検査の引き継ぎ](LIBXML2_CONTRACTS.md)
- [GEOS の曲線を使う側の契約](GEOS_OFFSET_CONTRACTS.md)
- [SDL の受け取り値の有効期間を引き継ぐ](SDL_RESULT_LIFETIMES.md)
- [libarchive のシークと読み取り状態](LIBARCHIVE_SEEK_STATE.md)
- [libzip の保存条件を引き継ぐ](LIBZIP_ARCHIVE_COMMIT.md)
- [simdutf の詳細 API](SIMDUTF_OBSERVATIONS.md)
- [zlib の入出力長](ZLIB_COUNTS.md)
- [Zstandard の資源管理](ZSTD_RESOURCES.md)
- [TurboJPEG の圧縮モードと画像ヘッダー](TURBOJPEG_MODE_STATE.md)
- [C ヘッダーからの宣言生成](C_HEADER_BINDINGS.md)
- [内部のレコードを改訂しても旧Cクライアントに同じ値を返す](NATIVE_CSV_METADATA.md)
- [依存の更新を利用側の公開境界で検証する](PROVIDER_REBINDING.md)
- [SQLite の共有準備処理とフラグ](SQLITE_PREPARE_SCOPE.md)
- [SQLite が返す借用とコピーの推論](BORROWED_VALUES.md)
- [SQLx の結果ストリーム](SQLX_STREAM_TERMINATION.md)
- [ffprobe の公開出力と時間長](FFPROBE_DURATION.md)
- [Parquet の列順と検索](PARQUET_ORDER.md)
- [jq の既存テストと発行条件](JQ_EXISTING_TESTS.md)
- [cJSON のソート契約](CJSON_SORT_POLICY.md)
- [fmt の出力条件の段階的な改訂](FMT_STATE_REVISIONS.md)

## 履歴と観測を使う保守

- [Git の文字列複製の一括変更](GIT_CHANGE_RULE.md)
- [Git の旧版から調べる変更と互換条件](GIT_PACKET_BOUNDARY.md)
- [Git の push に関する利用側契約](GIT_REPORT_CONTRACT.md)
- [bat のヘルプの別名による修正](PAGING_MAINTENANCE.md)
- [bat の旧実行ファイルからの契約抽出](PAGING_CONTRACT_TRANSFER.md)
- [bat の上流の変更との統合](PAGING_INTEGRATION.md)
- [fmt の範囲表示の要求を引き継ぐ](FMT_RANGE_HISTORY.md)
- [fmt の出力例から修正候補を選ぶ](FMT_REPAIR.md)
- [保守時のエージェントの探索費用](MAINTENANCE_TRACES.md)
- [変更位置に判断を保存する](MAINTENANCE_ANCHORS.md)
- [依頼例から検査条件と修正箇所を求める](MAINTENANCE_ISSUE_CHECKS.md)
