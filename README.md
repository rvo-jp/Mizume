# Mizume

**Agent-native Programming Language**

Mizume は、AI エージェントによるプログラムの理解・構築・変更に特化した、構造ベースのプログラミング言語です。プログラムの正本は意味グラフ（Semantic Program Graph、SPG）で、型、関数、参照、受け入れ条件を構造化データとして保持します。エージェントは専用の Construction Kernel を介してプログラムを操作します。

SPG の保存形式とエージェント向けの操作インターフェースは、それぞれの用途に合わせて最適化できます。エージェントは Kernel に名前、型、参照など、次の判断に必要な情報を問い合わせます。対象を指定した構造的な変更命令を送ると、Kernel が影響する箇所を更新し、確定前に検証します。 [設計と操作の流れ](docs/ARCHITECTURE.md)

## 現在できること

- 型付きの構造操作で、関数、配列、分岐、ループ、バイトバッファを編集できます。未完成の式は型付き Hole で表現し、変更はトランザクションで検証して確定します。[SPG と構造編集](docs/DESIGN.md)
- macOS arm64・x86_64 と GNU/Linux aarch64・x86_64 で、実行ファイル、動的ライブラリ、リンク可能なオブジェクトを生成できます。外部 C ライブラリの版を固定して動作を検証できます。公開関数と外部アダプターのヘッダーも SPG の署名から生成します。 [ネイティブ生成の構成](docs/ARCHITECTURE.md)・[Linux 上の CRC32C C ABI](docs/benchmarks/CRC32C_BENCHMARK.md#linux-aarch64-で既存の-c-利用側を使う)
- 要求と受け入れ条件を SPG に保存できます。対応する純粋な関数では、承認した旧版との互換性や独立した出力条件を全入力で検証できます。Kernel は、保存した条件で回帰の修復や実装候補の選択を行い、追加判断が必要な場合は候補を区別する観測を返せます。 [互換性の検証と復旧](docs/studies/SCALAR_COMPATIBILITY.md)・[出力条件と実装候補の選択](docs/studies/RESULT_POSTCONDITIONS.md)
- 保存例から条件分岐の委譲先を選び、構築した分岐を保持契約にできます。新しい C 入口に対応する旧例を Kernel が選んで引き継げます。 [分岐の構築](docs/PROTOCOL.md#保存例から条件分岐を組み立てる)・[C 入口への引き継ぎ](docs/benchmarks/CHANGE_REVIEW.md#新しい公開入口へ旧例を引き継ぐ)
- ファイルを一回読んで複数の結果を求める処理を構築できます。同じ SPG を配布条件に応じて発行し、更新が同値であることや区間を正しく結合できることを証明した場合に、参照表や並列処理を使えます。 [発行設定と実測](docs/studies/FILE_FOLD_SCHEDULE.md)
- 変更レビューでは、Git の基準版から影響する公開境界と要求を辿れます。旧 C 宣言と構造契約、影響する旧例を一度に照合し、回帰と判断待ちを示します。 [レビューの操作](docs/AGENT_INTEGRATION.md#変更範囲と検証状況を確認する)
- 発行時に、旧版の互換条件と今回の承認済み条件を指定できます。条件の消失や無断の書き換えを止め、指定した改訂を認めつつ、ほかの旧条件を実行ファイルや動的ライブラリで検証します。既存のネイティブ試験で候補を事前検証し、同じ承認と成果物での発行を要求できます。 [発行時の検証](docs/AGENT_INTEGRATION.md#検証した成果物を発行する)
- 既存の Rust・C++ などで作った共有ライブラリも、同じ C 互換契約で検査できます。配布物内の動的依存を含む構成を指定でき、旧版の観測を保持条件に取り込んでから Mizume の実装へ引き継げます。 [既存ライブラリでの検証](docs/AGENT_INTEGRATION.md#既存の共有ライブラリを承認済み契約で検査する)
- Codex CLI では MCP を通じた新規構築、別セッションでの仕様変更、回帰修正を実証しました。Claude Code では MCP 接続を確認済みで、認証後の構築・保守の比較が残っています。[接続手順](docs/AGENT_INTEGRATION.md)・[三方式での実証](docs/benchmarks/RLE_BENCHMARK.md#公開ポリシー契約での再計測)

Efficiency（総開発コスト）、Correctness（不正な変更の防止）、Reliability（継続保守での要求漏れ・回帰の防止）を個別に評価しています。公開 API では契約条件を自動で引き継ぎ、後続変更の回帰や承認済み試験の消失を発行前に検出できました。Rust・C++ も、同じ旧例と検査手順を使った比較で同じ回帰を検出できました。既存の開発環境を含む総費用や、実プロジェクトでの欠陥流出率での優位性は未実証です。 [評価基準](docs/EVALUATION.md#中長期の採用基準)・[LZ4 の三方式比較](docs/studies/LZ4_COMPATIBILITY.md#公開ラッパーで契約を引き継ぐ)・[開発コストの比較](docs/benchmarks/API_MIGRATION.md#6-規模を通じた公開-api-移行の判定)

## 再現

Rust 1.89 以降と Clang が必要です。macOS は arm64 または x86_64 と Apple Command Line Tools、Linux は aarch64 または x86_64 の GNU 環境と Clang、GNU binutils、C/C++ の開発ライブラリを使います。Debian 13 の aarch64 仮想機と x86_64 の QEMU ユーザーモードで確認しました。以下はリポジトリのルートで実行します。

```sh
cargo build --locked
repo="$PWD"
demo_dir="$(mktemp -d)"
(
  cd "$demo_dir" || exit 1
  "$repo/target/debug/mizume" session demo.spg.json < "$repo/examples/create.jsonl"
  "$repo/target/debug/mizume" session demo.spg.json < "$repo/examples/update.jsonl"
  ./demo-v1; printf 'demo-v1 exit: %s\n' "$?"
  ./demo-v2; printf 'demo-v2 exit: %s\n' "$?"
)
```

初版は終了コード 30、変更後は 56 を返します。再生中に表示される失敗応答は、型、構造、操作エラーの回復を確認するものです。スナップショットと実行ファイルは `demo_dir` に残ります。統合テストは `cargo test --locked` で実行できます。

[配列、TSV、バイナリ処理の再生例](examples/README.md)もあります。

## 文書

- [文書とリポジトリの案内](docs/README.md)
- [Codex CLI と Claude Code から使う](docs/AGENT_INTEGRATION.md)
- [比較ベンチマーク](docs/benchmarks/README.md)・[研究事例](docs/studies/README.md)
- [未完了の作業](TODO.md)
