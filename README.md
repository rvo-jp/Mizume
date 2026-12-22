# Mizume
<!-- authority: agent -->

**Agent-native Programming Language**

Mizume は、AI エージェントによるプログラムの理解・構築・変更に特化した、構造ベースのプログラミング言語です。プログラムの正本は意味グラフ（Semantic Program Graph、SPG）で、型、関数、参照、受け入れ条件を構造化データとして保持します。エージェントは専用の Construction Kernel を介してプログラムを操作します。

[研究の目標と A・B の役割](docs/research/VISION.md)・[文書一覧](docs/README.md)

## 再現

[公開済みの技術プレビューと再現方法](docs/guide/RELEASE.md#公開済みの技術プレビュー)

### 開発版の取得とビルド

GitHub でリポジトリにアクセスできる環境で、ソースを取得します。

```sh
git clone https://github.com/rvo-jp/Mizume.git
cd Mizume
```

リポジトリのルートでビルドします。Rust 1.89 以降と Clang が必要です。macOS は arm64 または x86_64 と Apple Command Line Tools、GNU/Linux は aarch64 または x86_64 と Clang、GNU binutils、C/C++ の開発ライブラリを使います。

```sh
cargo build --release --locked
./target/release/mizume --version
```

### 最初のプログラムを動かす

同じディレクトリで次を実行すると、[TSV 集計の構造操作](examples/tsv.jsonl)からネイティブ実行ファイルを作り、3行の入力を集計します。

```sh
mizume_repo="$PWD"
mizume_demo_dir="$(mktemp -d)"
(
  set -eu
  cd "${mizume_demo_dir:?}"
  "$mizume_repo/target/release/mizume" session aggregate.spg.json \
    < "$mizume_repo/examples/tsv.jsonl" > session.jsonl
  printf 'A\t4\nB\t5\nA\t3\n' > input.tsv
  ./aggregate input.tsv output.tsv
  cat output.tsv
  printf '作業先 %s\n' "$mizume_demo_dir"
)
```

出力は `A` が7、`B` が5、`C` と `D` が0です。作業先に `aggregate.spg.json`、実行ファイル、構造操作の応答ログが残ります。

### 次に試す

- [Codex CLI と Claude Code で編集する](docs/guide/AGENT_INTEGRATION.md#接続の設定)
- [作成・変更・回復の実行例](examples/README.md)
- [標準ライブラリ](mizume/stdlib/README.md)

## 現在できること

型付きの構造操作で関数・分岐・ループを編集し、検証済みの SPG からネイティブ成果物を生成できます。ファイル処理や既存 C ライブラリとの連携を扱えます。 [言語と操作の参照](docs/reference/README.md)・[進行中の作業](TODO.md)

## ライセンス

Mizume 本体は [Apache-2.0](LICENSE) です。第三者由来のコードと資料には各出典の利用条件が適用されます。
