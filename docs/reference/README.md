# 言語と操作の参照
<!-- authority: agent -->

| 調べたいこと | 参照先 |
| --- | --- |
| SPG の型と評価規則 | [意味論](DESIGN.md)・[ノードの調べ方](NODES.md) |
| バイト列の所有、借用、配列 | [資源の所有と貸出](MEMORY.md) |
| JSON Lines の基本操作、応答、作業版と確定版 | [セッションと保存](SESSION.md) |
| ディスク形式、安定 ID、保存例の共有 | [SPG のスナップショット](SNAPSHOTS.md) |
| エージェントの照会・編集、MCP の入出力 | [CLI・MCP のエージェント向け操作](AGENT_TOOLS.md) |
| 公開入口の署名、作用・契約、保存例による選択 | [公開インターフェースを照会する](PUBLIC_INTERFACES.md) |
| CLI の引数、標準入出力、ファイルの取得 | [実行入口とファイル入出力](FILE_IO.md) |
| バイト、ブロック、論理行の走査、索引 | [バイトとブロックの畳み込み](FILE_FOLDS.md)・[行の処理と索引](FILE_RECORDS.md) |
| 二入力の行の比較、併合、順序の検査 | [二入力の行を比較・統合する](FILE_PAIRS.md) |
| ファイルの許可、パスの役割、読み取り予算 | [ファイルの許可と読み取り予算](FILE_POLICY.md) |
| 実行結果の候補と確定、入力の上書き防止 | [実行結果の発行](FILE_PUBLICATION.md) |
| C の型、借用と資源、外部呼び出し | [C と C++ の相互運用](C_INTEROP.md) |
| 外部アーカイブの固定・更新、静的ライブラリの生成 | [ネイティブライブラリのリンクと生成](NATIVE_LINKS.md) |
| C ヘッダーと既存ライブラリの契約・検証 | [C の契約を作成・検証する](C_CONTRACTS.md) |
| モジュールの依存・組み立て・関数の公開 | [モジュールの依存と組み立て](MODULES.md) |
| 呼び出しの改訂と公開入口の維持 | [構造編集と互換変更](EDITING.md) |
| 契約や保存例を使った未完成の実装の補完 | [契約に従った実装の補完](COMPLETION.md) |
| 公開関数の受け入れ条件 | [保存例の指定と引き継ぎ](VERIFICATION.md)・[検証と診断](VERIFICATION.md#保存した条件を実行する) |
| 変更と回帰 | [変更のレビュー](CHANGE_REVIEW.md)・[回帰の修復](RECOVERY.md) |
| 全入力の互換性・事後条件、仕様を変えてよい範囲 | [公開関数の結果を制約する](RESULT_CONTRACTS.md) |
| 観測や証明を別の版・処理系・操作で使う条件 | [検証の証拠を引き継ぐ](VERIFICATION_EVIDENCE.md) |
| 発行、再試行、候補の比較と選択 | [成果物の検証と発行](DELIVERY.md) |
| 発行ホストの承認、資源の上限、外部の試験 | [発行環境の設定](DELIVERY_POLICY.md)・[ネイティブの発行検査](NATIVE_PROBES.md) |
| Git のマージドライバーと統合時の検査 | [Git での構造統合](BRANCH_MERGE.md) |

[Mizume の文書一覧](../README.md)・[Codex CLI と Claude Code での編集](../guide/AGENT_INTEGRATION.md)
