# 比較ベンチマークの報告

各報告に課題の仕様、比較条件、計測結果、再現手順があります。共通の指標と採用の判定は [評価方針](../EVALUATION.md)、実行コードの場所は [ベンチマークの案内](../../benchmarks/README.md) を参照してください。

## 構造操作と初期の比較

- [初期の構築・保守試験](EARLY_AGENT_TRIALS.md)

## API の変更と回帰の修復

- [API 照会の情報量と表示形式](API_PRESENTATION.md)
- [公開 API の大規模な移行](API_MIGRATION.md)
- [公開 API の変更レビュー](CHANGE_REVIEW.md)
- [Git 履歴からの回帰修復](HISTORY_RECOVERY.md)
- [回帰修復のモデル呼び出しと累積入力](REPAIR_ROUNDS.md)

## 既存ソフトウェアの継続保守

- [XXH32 の継続保守](INTEGRATED_MAINTENANCE.md)
- [CRC32C の導入と継続保守](CRC32C_BENCHMARK.md)
- [状態を持つソフトウェアの継続保守](STATEFUL_MAINTENANCE.md)

## ファイル処理 CLI

- [TSV 集計](TSV_BENCHMARK.md)
- [16進デコーダー](HEX_BENCHMARK.md)
- [ランレングス展開](RLE_BENCHMARK.md)
- [バイト頻度表](HISTOGRAM_BENCHMARK.md)
- [長さ付きレコード抽出](FRAME_BENCHMARK.md)

アルゴリズムの導出や実行方式の比較は [研究事例](../studies/README.md#実装の導出と発行) から辿れます。
