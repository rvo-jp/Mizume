# Coctra から Mizume への移行

既存のチェックアウトで Git のリモートを更新し、改名後の処理系をビルドする。

```sh
git remote set-url origin https://github.com/rvo-jp/Mizume.git
git pull --ff-only
cargo build --locked
```

実行ファイルは `target/debug/mizume`、リリースビルドでは `target/release/mizume`。既存の `*.spg.json` は新しい実行ファイルで開ける。SPG の形式番号、ノード ID、構造操作名、診断コードは引き続き同じものを使う。旧版の処理系との同時編集を防ぐため、両版がディレクトリ単位の `.coctra.lock` を共有する。

MCP クライアントの実行パスを `mizume` に更新する。新規登録には `mizume` を接続名として使う。既存の `coctra` という接続名も、実行パスを更新すれば利用できる。Git の設定に `merge=coctra` がある場合は `merge.coctra.driver` のコマンドを `mizume merge-driver %O %A %B %P` に更新する。新規プロジェクトでは `merge=mizume` を使用する。 [MCP の登録例](AGENT_INTEGRATION.md)・[Git の設定例](BRANCH_MERGE.md#使い方)

処理系の環境変数には `MIZUME_Z3`、`MIZUME_NATIVE_ARCHIVES`、`MIZUME_NATIVE_TIMEOUT_MS` を使う。それぞれ新しい名前が未設定なら、対応する `COCTRA_` の名前を読む。

過去の計測データには、当時の試行を再採点できるよう、方式名 `coctra`、元のログの識別子、実行ファイルのハッシュを残している。ハッシュを固定した再現には、報告が指定する版の実行ファイルを使う。 [ベンチマーク](../benchmarks/README.md)
