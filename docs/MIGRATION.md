# 既存プロジェクトの設定更新

既存のチェックアウトで Git のリモートを更新し、Mizume をビルドする。

```sh
git remote set-url origin https://github.com/rvo-jp/Mizume.git
git pull --ff-only
cargo build --locked
```

実行ファイルは `target/debug/mizume`、リリースビルドでは `target/release/mizume` に生成される。既存の `*.spg.json` を開く前に、旧版の処理系を終了する。Mizume はディレクトリ単位の `.mizume.lock` を使う。以前の処理系とはロックを共有しない。既存の検証証跡は、承認済みの SPG を使って新しい処理系で生成し直す。

MCP クライアントで接続名と実行パスを `mizume` に更新する。Git の `.gitattributes` では `merge=mizume` を指定し、`merge.mizume.driver` に `mizume merge-driver %O %A %B %P` を設定する。 [MCP の登録例](AGENT_INTEGRATION.md)・[Git の設定例](BRANCH_MERGE.md#使い方)

処理系の環境変数には `MIZUME_Z3`、`MIZUME_NATIVE_ARCHIVES`、`MIZUME_NATIVE_TIMEOUT_MS` を使う。発行環境は `MIZUME_RELEASE_POLICY` で承認を固定できる。 [発行環境の設定](AGENT_INTEGRATION.md#発行環境で承認条件を固定する)

計測記録の方式名と参照先は現在の名称に揃えている。実測値、計測に使用した実行ファイルのハッシュ、実測対象の Git コミットは計測時の値を保存する。計測時のプロンプトやツール設定をそのまま使う場合は、Git 履歴から計測当時のスクリプトと記録を取得する。 [ベンチマーク](../benchmarks/README.md)
