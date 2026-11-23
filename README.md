# Coctra

自然言語で伝えた要求をもとに、LLM とコンパイラが協働してプログラムを構築する開発基盤です。プログラムは意味グラフ（SPG）として保存され、Construction Kernel の構造操作を通じて編集されます。

初期 MVP は、型・関数・変数・式・分岐・ループ・呼び出しを扱います。JSON Lines の操作で型付き Hole、トランザクション、構造差分、診断を利用でき、macOS arm64 で確定版からネイティブ実行ファイルを生成できます。要求の本文、実装へのリンク、終了コードの受け入れ条件を SPG に保存できます。

Codex CLI や Claude Code からは [MCP 接続手順](docs/AGENT_INTEGRATION.md) に従って利用できます。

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

## 文書

- [ビジョンと設計原則](docs/VISION.md)
- [アーキテクチャ](docs/ARCHITECTURE.md)
- [SPG と構造編集の設計](docs/DESIGN.md)
- [既存エージェントとの接続](docs/AGENT_INTEGRATION.md)
- [構造操作プロトコル](docs/PROTOCOL.md)
- [先行技術と設計判断](docs/RESEARCH.md)
- [実証と比較評価](docs/EVALUATION.md)
- [作業状況](TODO.md)
