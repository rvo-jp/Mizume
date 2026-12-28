# 既存エージェントとの接続
<!-- authority: agent -->

Codex CLI と Claude Code は、Mizume をローカルの stdio MCP サーバーとして起動できる。サーバーは設定された一つの SPG を扱う。専用モデルのセットアップは不要。

## 接続の設定

[開発版をビルド](../../README.md#開発版の取得とビルド)した後、リポジトリのルートで次のように登録する。例では `demo.spg.json` を作業先とする。既存のプロジェクトを編集する場合は、対象 SPG の絶対パスを指定する。対象ディレクトリは事前に用意する。

```sh
codex mcp add mizume -- "$PWD/target/release/mizume" mcp "$PWD/demo.spg.json"
claude mcp add --transport stdio mizume -- "$PWD/target/release/mizume" mcp "$PWD/demo.spg.json"
```

接続後は `overview` で対象の版と公開入口を確認する。次に `describe` で必要な操作だけ調べ、`apply` で変更し、`verify` で保存条件を照合する。別の接続が確定した版で作業する場合は、保持した作業版を処理してから `overview` に `refresh:true` を指定する。 [操作と応答の仕様](../reference/AGENT_TOOLS.md)・[Codex の接続手順](https://developers.openai.com/codex/mcp/)・[Claude Code の接続手順](https://code.claude.com/docs/en/mcp)

## シェルから同じ構造操作を呼ぶ

`mizume call` は 1 コマンドで 1 操作を実行する。引数は MCP と共通。道具の一覧は `mizume tools`、すべての入力スキーマは `mizume tools --full` で取得する。

```sh
mizume call demo.spg.json overview '{"names":["fee"]}'
mizume call demo.spg.json apply - < edits.json
```

[別セッションの版を照合する](../reference/SESSION.md#保存時の照合とロック)・[終了コードと応答](../reference/AGENT_TOOLS.md#単発の-cli-呼び出し)

## 保守作業の手順

| 作業 | 操作 |
| --- | --- |
| 公開関数を選ぶ | [型、ファイル作用、保存契約で候補を調べる](../reference/PUBLIC_INTERFACES.md#型とファイル作用で呼び出し先を探す) |
| 変更をレビューする | [影響先、保存条件、基準版との回帰を調べる](../reference/CHANGE_REVIEW.md#変更範囲と検証状況を確認する) |
| 作業版を直す | [失敗した一括編集を同じ接続で再開する](../reference/AGENT_TOOLS.md#失敗した編集の再開) |
| C ライブラリの契約を引き継ぐ | [既存ライブラリを検査する](../reference/C_CONTRACTS.md#既存の共有ライブラリを承認済み契約で検査する)・[保持例の候補を作る](#旧ライブラリから保持例の候補を作る) |

### 検証した成果物を発行する

開発中は `build` で確定版をビルドする。引き渡すときは `deliver` を使う。 [発行の引数、承認条件、結果の確認と再試行](../reference/DELIVERY.md#通常の発行と再試行)

### 発行環境で承認条件を固定する

CI や発行担当のプロセスに承認条件を置く。 [発行ポリシーの設定](../reference/DELIVERY_POLICY.md#発行に使う承認を環境で固定する)・[候補の比較](../reference/DELIVERY.md#確定前に発行候補を比較する)

### 旧ライブラリから保持例の候補を作る

公開境界を `declare_c_contracts` などで準備する。入力ファイルには対象の公開 ID と、要求文、論理引数、出力用の初期バイト列を書く。

```json
{"export":6,"cases":[{"statement":"正常なブロックの展開結果を保持する","inputs":[[16,90],{"output":{"initial":[0]}}]}]}
```

```sh
mizume observe-library contract.spg.json build/libdecoder.dylib include/decoder.h inputs.json > observed.json
mizume call contract.spg.json apply '{"revision":1,"edits":[{"op":"retain_c_observations","observations":"observed.json"}]}'
```

旧版が仕様を満たすと判断できる入力と、出力領域の全体を比較できる例を選ぶ。候補 JSON の結果を確認してから、出力に含まれる確定リビジョンを `apply` に指定する。登録後の承認記録は `check-library` で取得できる。 [件数とサイズの上限](../reference/C_CONTRACTS.md#旧ライブラリから保持例を準備する)・[zlib の実測](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/ZLIB_COUNTS.md#旧バイナリが返す値を保持例にする)

既存の共有ライブラリを CI で検査する場合は、承認済みの契約ファイルを使い、Rust・C++ などの通常のビルドで用意したライブラリに対して実行する。 [判定と観測記録の仕様](../reference/C_CONTRACTS.md#既存の共有ライブラリを承認済み契約で検査する)

```sh
mizume check-library approved.spg.json build/libdecoder.dylib include/decoder.h
```
