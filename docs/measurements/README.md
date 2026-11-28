# 測定データ

[比較ベンチマーク](../benchmarks/README.md) と [研究事例](../studies/README.md) の報告が、使用したデータに直接リンクしています。測定の前提、各指標の意味、再現コマンドは該当する報告にあります。

- JSON は測定や採点の結果、JSON Lines は試行ごとの記録です。一部のログは gzip で圧縮しています。
- 対応するソース、SPG、検証資料を伴う記録では、それらもこのディレクトリ内に保存しています。
- 再計測に使う入力、ワークツリー、ビルド出力の配置は [ベンチマークの案内](../../benchmarks/README.md#作業ディレクトリ) を参照してください。

## ネイティブ生成と初回配布の予行

- [実行ファイル・共有ライブラリ・オブジェクトの四環境検証](native-portability/artifacts/results.json)
- 静的アーカイブの再ビルドと利用側の照合。 [macOS](native-portability/static-archives/macos.json)・[GNU/Linux](native-portability/static-archives/linux.json)
- [ファイル処理 CLI の四環境検証](native-portability/file-clis/results.json)
- [ソースからの再ビルド、CLI と MCP、既存 SPG のリリース予行](native-portability/release-build/results.json)

## 新規実験の配置

ライブラリごとにまとまっている測定は `docs/measurements/<対象>/` から探せます。関連する再現コードは `benchmarks/compatibility/<対象>/` にあります。新しい測定は実験ごとのディレクトリにまとめます。

```text
docs/measurements/<対象>/<実験名>/
  results.json
  trials.jsonl
  snapshots/
```

特定のライブラリを対象にしない単独の実験には `docs/measurements/<実験名>/` を使います。ネイティブ生成の移植性のように複数の実験を同じ目的で参照する場合は、`native-portability/<実験名>/` のようにまとめます。

必要なファイルだけを置きます。試行ログを添える場合は集計と対応付け、再検証に必要な SPG や採点時点のソースがあればスナップショットも含めます。実行コードや再利用する固定入力の場所は [ベンチマークの案内](../../benchmarks/README.md) を参照してください。報告からは実験のディレクトリか、利用した個別ファイルにリンクします。

既存の報告や再現スクリプトは、従来のパスにある測定データを参照できます。
