# Mizume の作業指示
<!-- authority: agent -->

- 設計と実装に `$codebase-design` を使う。
- 処理系、標準ライブラリ、言語の契約試験は `mizume/` に置く。ローカル開発用の操作は Rust で `xtask/` に実装する。
- 論理的な区切りでコミットし、プッシュする。ユーザーの作業差分を自分のコミットに含めない。
- 完了時に不要になったコード、文書、試験、一時成果物を削除する。

[目標](docs/VISION.md)・[未完了の作業](TODO.md)・[開発手順](docs/DEVELOPMENT.md)
