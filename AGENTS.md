# Mizume の作業指示
<!-- authority: agent -->

- 設計と実装に `$codebase-design` を使う。
- [Research B の記録](research/b-spg/REPRESENTATION.md)・[設計案](research/b-spg/DESIGN.md)を起点に、この分岐の問いと検証を決める。成果は前提・観測・未解決の問いを添えて `main` に渡す。 [研究と統合](https://github.com/rvo-jp/Mizume/blob/main/docs/guide/DEVELOPMENT.md#研究と統合)
- 処理系、標準ライブラリ、言語の契約試験は `mizume/` に置く。ローカル開発用の操作は Rust で `xtask/` に実装する。
- 論理的な区切りでコミットし、プッシュする。ユーザーの作業差分を自分のコミットに含めない。
- 完了時に不要になったコード、文書、試験、一時成果物を削除する。

[この作業ツリーの開発手順](docs/guide/DEVELOPMENT.md)
