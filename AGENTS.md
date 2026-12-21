# Mizume の作業指示
<!-- authority: agent -->

- 設計・実装・保守に `$codebase-design` を使い、文書・コード・ディレクトリ構造で情報隠蔽を重視する。 [保守の基準](docs/guide/DEVELOPMENT.md#main-の保守)
- [研究の核となる指針](docs/research/VISION.md#研究の核となる指針) と [初期版で示す成果](docs/research/VISION.md#初期版で示す成果) から研究の優先順位を決める。試作は検証したい仮説と次の設計判断に結び付ける。実測の対照は、結果がその判断に役立つ場合に用意する。配布の準備は配布を判断する段階で行う。
- `main` は統合・品質管理・保守を担当する。研究担当は `research/a-kernel` と `research/b-spg` の独立した作業ツリーで変更・コミットする。 [研究と統合](docs/guide/DEVELOPMENT.md#研究と統合)
- 処理系、標準ライブラリ、言語の契約試験は `mizume/` に置く。ローカル開発用の操作は Rust で `xtask/` に実装する。
- 論理的な区切りでコミットし、プッシュする。ユーザーの作業差分を自分のコミットに含めない。
- 完了時に不要になったコード、文書、試験、一時成果物を削除する。

[目標](docs/research/VISION.md)・[未完了の作業](TODO.md)・[開発手順](docs/guide/DEVELOPMENT.md)
