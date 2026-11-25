# Coctra

**Beyond Programming Languages.**

人が自然言語で伝えた要求をもとに、AI エージェントと Construction Kernel がネイティブソフトウェアを構築・保守する開発基盤です。プログラムと受け入れ条件を意味グラフ（SPG）に保存し、構造操作と確定時の検証で、エージェントの作業と後続変更での誤りを減らすことを目指します。

## 現在できること

- 型付きの構造操作で、関数、配列、分岐、ループ、バイトバッファを編集できます。未完成の式は型付き Hole で表現し、変更はトランザクションで検証して確定します。[SPG と構造編集](docs/DESIGN.md)
- macOS arm64 向けに、実行ファイル、動的ライブラリ、リンク可能なオブジェクトを生成できます。外部 C ライブラリの版を固定して動作を検証できます。公開関数と外部アダプターのヘッダーも SPG の署名から生成します。 [ネイティブ生成の構成](docs/ARCHITECTURE.md)・[simdutf との連携](docs/studies/SIMDUTF_OBSERVATIONS.md#外部ビルドで-simdutf-を差し替える)
- 要求と受け入れ条件を SPG に保存できます。Kernel は、保存した例と互換方針から候補が一意に決まる場合に回帰を修復し、判断を要する場合は候補を区別できる観測を返します。[修復操作](docs/PROTOCOL.md#git-履歴から参照版を選んで回帰を直す)
- 変更レビューでは、Git の基準版から影響する公開境界と要求を辿れます。旧 C 宣言と構造契約、影響する旧例を一度に照合し、回帰と判断待ちを示します。 [レビューの操作](docs/AGENT_INTEGRATION.md#変更範囲と検証状況を確認する)
- Codex CLI では MCP を通じた新規構築、別セッションでの仕様変更、回帰修正を実証しました。Claude Code では MCP 接続を確認済みで、認証後の構築・保守の比較が残っています。[接続手順](docs/AGENT_INTEGRATION.md)・[三方式での実証](docs/benchmarks/RLE_BENCHMARK.md#公開ポリシー契約での再計測)

Efficiency（総開発コスト）、Correctness（不正な変更の防止）、Reliability（継続保守での要求漏れ・回帰の防止）を個別に評価しています。公開 API の試験では、Coctra に保存した契約が後続の回帰を確定前に止めた例があります。同じ受け入れ例を事前配布した条件では、三方式とも試験で回帰を検出できました。実プロジェクトでの品質向上と、開発コストの大幅な改善は未実証です。[評価基準](docs/EVALUATION.md#中長期の採用基準)・[回帰予防の試験](docs/benchmarks/API_MIGRATION.md#復旧後の提出物が同じ回帰を防げるか)・[開発コストの比較](docs/benchmarks/API_MIGRATION.md#6-規模を通じた公開-api-移行の判定)

## 再現

macOS arm64、Rust 1.89 以降、Apple Command Line Tools の `clang` が必要です。以下はリポジトリのルートで実行します。

```sh
cargo build --locked
repo="$PWD"
demo_dir="$(mktemp -d)"
(
  cd "$demo_dir" || exit 1
  "$repo/target/debug/coctra" session demo.spg.json < "$repo/examples/create.jsonl"
  "$repo/target/debug/coctra" session demo.spg.json < "$repo/examples/update.jsonl"
  ./demo-v1; printf 'demo-v1 exit: %s\n' "$?"
  ./demo-v2; printf 'demo-v2 exit: %s\n' "$?"
)
```

初版は終了コード 30、変更後は 56 を返します。再生中に表示される失敗応答は、型、構造、操作エラーの回復を確認するものです。スナップショットと実行ファイルは `demo_dir` に残ります。統合テストは `cargo test --locked` で実行できます。

[配列、TSV、バイナリ処理の再生例](examples/README.md)もあります。

## 文書

- [文書一覧](docs/README.md)
- [既存エージェントとの接続](docs/AGENT_INTEGRATION.md)
- [評価方針と採用基準](docs/EVALUATION.md)
- [未完了の作業](TODO.md)
