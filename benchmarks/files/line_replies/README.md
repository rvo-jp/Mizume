# 停留所名を一件ずつ照会する比較
<!-- authority: agent -->

CTAの2026年11月30日取得時のZIPを用意します。使用した版のSHA-256は `ddbf306e6a57e419437fe01c4e865372f031c0a9626b93214b418457c21b72b4` です。記録で指定した版の [MizumeのCLI](../../../apps/gtfs-stop-query/README.md) を発行します。Rustはこの枝のソースと固定した依存を使ってビルドします。

```sh
cargo build --release --locked --manifest-path benchmarks/files/projection_rust/Cargo.toml \
  --bin gtfs-stop-query-rust
python3 benchmarks/files/line_replies/compare_sessions.py \
  "$cta_archive" "$mizume_query" "$rust_query" "$results"
```

Pythonの標準CSVパーサーで元表を読みます。IDを整列して47件おきに選び、未登録と形式違反を一件ずつ追加します。独立したクライアントは入力を開いたまま、一件を送って応答を受け取ってから次へ進みます。両プログラムの応答を同じ名前表と比較し、準備1回、本計測7回を交互の順序で実行します。追加の実行で、最初の応答後に作業用の名前表を削除しても索引が使えることを確認します。性能計測はこの対話条件を対象とします。複数の失敗時の診断と扱いはMizume側の保存条件とフレームの専用試験で確認します。
