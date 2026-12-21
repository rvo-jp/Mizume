# Mizume の作業指示
<!-- authority: agent -->

- 設計と実装に `$codebase-design` を使う。
- [Research A・B 共通の中心仮説](docs/research/VISION.md#research-ab-共通の中心仮説) と [初期版で示す成果](docs/research/VISION.md#初期版で示す成果) から研究の優先順位を決める。試作は次の設計判断に結び付け、配布の準備は配布を判断する段階で行う。
- 処理系、標準ライブラリ、言語の契約試験は `mizume/` に置く。ローカル開発用の操作は Rust で `xtask/` に実装する。
- 論理的な区切りでコミットし、プッシュする。ユーザーの作業差分を自分のコミットに含めない。
- 完了時に不要になったコード、文書、試験、一時成果物を削除する。

[目標](docs/research/VISION.md)・[未完了の作業](TODO.md)・[開発手順](docs/guide/DEVELOPMENT.md)
