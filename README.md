# Coctra

**Beyond Programming Languages.**

人が自然言語で伝えた要求をもとに、AI エージェントと Construction Kernel がネイティブソフトウェアを構築・保守する開発基盤です。プログラムと受け入れ条件を意味グラフ（SPG）に保存し、構造操作と確定時の検証で、エージェントの作業と後続変更での誤りを減らすことを目指します。

## 現在できること

- 型付きの構造操作で、関数、配列、分岐、ループ、バイトバッファを編集できます。未完成の式は型付き Hole で表現し、変更はトランザクションで検証して確定します。[SPG と構造編集](docs/DESIGN.md)
- macOS arm64 向けに、実行ファイル、動的ライブラリ、リンク可能なオブジェクトを生成できます。外部 C ライブラリの版を固定して動作を検証できます。公開関数と外部アダプターのヘッダーも SPG の署名から生成します。 [ネイティブ生成の構成](docs/ARCHITECTURE.md)・[simdutf との連携](docs/studies/SIMDUTF_OBSERVATIONS.md#外部ビルドで-simdutf-を差し替える)
- 要求と受け入れ条件を SPG に保存できます。Kernel は、保存した例と互換方針から候補が一意に決まる場合に回帰を修復し、判断を要する場合は候補を区別できる観測を返します。対応する純粋な関数では、承認した版と全入力の結果を照合し、過去のフィールド対応から回帰を復旧できます。 [修復操作](docs/PROTOCOL.md#git-履歴から参照版を選んで回帰を直す)・[互換性の検証と復旧](docs/studies/SCALAR_COMPATIBILITY.md)
- 保存例から条件分岐の委譲先を選び、構築した分岐を保持契約にできます。新しい C 入口に対応する旧例を Kernel が選んで引き継げます。 [分岐の構築](docs/PROTOCOL.md#保存例から条件分岐を組み立てる)・[C 入口への引き継ぎ](docs/benchmarks/CHANGE_REVIEW.md#新しい公開入口へ旧例を引き継ぐ)
- 変更レビューでは、Git の基準版から影響する公開境界と要求を辿れます。旧 C 宣言と構造契約、影響する旧例を一度に照合し、回帰と判断待ちを示します。 [レビューの操作](docs/AGENT_INTEGRATION.md#変更範囲と検証状況を確認する)
- 発行時に、旧版の互換条件と今回の承認済み条件を指定できます。条件の消失や無断の書き換えを止め、指定した改訂を認めつつ、ほかの旧条件を実行ファイルや動的ライブラリで検証します。 [発行時の検証](docs/AGENT_INTEGRATION.md#検証した成果物を発行する)
- Codex CLI では MCP を通じた新規構築、別セッションでの仕様変更、回帰修正を実証しました。Claude Code では MCP 接続を確認済みで、認証後の構築・保守の比較が残っています。[接続手順](docs/AGENT_INTEGRATION.md)・[三方式での実証](docs/benchmarks/RLE_BENCHMARK.md#公開ポリシー契約での再計測)

Efficiency（総開発コスト）、Correctness（不正な変更の防止）、Reliability（継続保守での要求漏れ・回帰の防止）を個別に評価しています。公開 API では契約条件を自動で引き継ぎ、後続変更の回帰や承認済み試験の消失を発行前に検出できました。Rust・C++ も、同じ旧例と検査手順を使った比較で同じ回帰を検出できました。既存の開発環境を含む総費用や、実プロジェクトでの欠陥流出率での優位性は未実証です。 [評価基準](docs/EVALUATION.md#中長期の採用基準)・[LZ4 の三方式比較](docs/studies/LZ4_COMPATIBILITY.md#公開ラッパーで契約を引き継ぐ)・[開発コストの比較](docs/benchmarks/API_MIGRATION.md#6-規模を通じた公開-api-移行の判定)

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
