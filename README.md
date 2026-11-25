# Coctra

**Beyond Programming Languages.**

人が自然言語で伝えた要求からソフトウェアを構築・保守する際に、LLM が読む情報、行う判断、送る編集を減らす開発基盤です。プログラムは意味グラフ（SPG）として保存され、Construction Kernel の構造操作を通じて編集されます。

## 現在できること

- 型付きの構造操作で、関数、配列、分岐、ループ、バイトバッファを編集できます。未完成の式は型付き Hole で表現し、変更はトランザクションで検証して確定します。[SPG と構造編集](docs/DESIGN.md)
- macOS arm64 向けに、ファイル入出力を行う実行ファイルと、公開 C ABI を持つ動的ライブラリを生成できます。[ネイティブ生成の構成](docs/ARCHITECTURE.md)・[動的ライブラリの仕様](docs/DESIGN.md#c-から呼べる動的ライブラリ)
- 要求と受け入れ条件を SPG に保存できます。Kernel は、保存した例と互換方針から候補が一意に決まる場合に回帰を修復し、判断を要する場合は候補を区別できる観測を返します。[修復操作](docs/PROTOCOL.md#git-履歴から参照版を選んで回帰を直す)
- Codex CLI では MCP を通じた新規構築、別セッションでの仕様変更、回帰修正を実証しました。Claude Code では MCP 接続を確認済みで、認証後の構築・保守の比較が残っています。[接続手順](docs/AGENT_INTEGRATION.md)・[三方式での実証](docs/benchmarks/RLE_BENCHMARK.md#公開ポリシー契約での再計測)

Rust・C++ に対する大幅な開発コストの優位性は未実証です。180 セッションの公開 API 移行では、最大規模の累積入力が Rust 比 101.9%、C++ 比 107.0% でした。XXH32 の二回帰では、Coctra が 48 候補から 2 件を選び、Rust・C++ の対照も事前に用意した Git とカバレッジのスクリプトで同じ修復を得ました。[API 移行の結果](docs/benchmarks/API_MIGRATION.md#6-規模を通じた公開-api-移行の判定)・[回帰修復の結果](docs/benchmarks/HISTORY_RECOVERY.md#故障を-git-に保存する前に直す)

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
