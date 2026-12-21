# Mizume
<!-- authority: agent -->

**Agent-native Programming Language**

Mizume は、AI エージェントによるプログラムの理解・構築・変更に特化した、構造ベースのプログラミング言語です。プログラムの正本は意味グラフ（Semantic Program Graph、SPG）で、型、関数、参照、受け入れ条件を構造化データとして保持します。エージェントは専用の Construction Kernel を介してプログラムを操作します。

SPG の保存形式とエージェント向けの操作インターフェースは、それぞれの用途に合わせて最適化できます。エージェントは Kernel に名前、型、参照など、次の判断に必要な情報を問い合わせます。対象を指定した構造的な変更命令を送ると、Kernel が影響する箇所を更新し、確定前に検証します。 [設計と操作の流れ](docs/ARCHITECTURE.md)

Mizume の研究では、製品全体で繰り返される判断を一度記録し、以後の構築・変更・検証で Kernel が再利用できるかを調べています。その仕組みがエージェントの仕事や誤りをどう減らせるかを設計から論じ、実測は重要な前提や効果を確かめるために使います。 [研究の指針](docs/research/VISION.md#研究の核となる指針)・[現在の開発計画](TODO.md#現在の長期研究目標)

## 再現

macOS arm64とGNU/Linux arm64のバイナリ、ビルド用ソース、再現用のデモを技術プレビューで配布しています。各版の利用条件はリリースノートに記載します。 [技術プレビュー一覧](https://github.com/rvo-jp/Mizume/releases)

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

### ソースに含まれるアプリを発行する

リポジトリまたはソース配布物のルートで、アプリ名と未作成の出力先を指定します。処理系は自動でビルドされます。

```sh
work="$(mktemp -d)"
cargo xtask app build parquet-footer "$work/parquet-footer"
"$work/parquet-footer/parquet-footer" --help
```

発行時に依存モジュールの承認値と保存条件を照合し、実行ファイルと SPG を同じディレクトリに確定します。ビルド済み処理系を使う場合は `--mizume`、承認アーカイブを指定する場合は `--archives` を使います。アーカイブは処理系と同じ場所の `native-archives/` からも検出できます。 [開発手順](docs/guide/DEVELOPMENT.md#日常の検査)

### 次に試す

- [Codex CLI と Claude Code で編集する](docs/guide/AGENT_INTEGRATION.md#接続の設定)
- [作成・変更・回復の実行例](examples/README.md)
- [CSV・TSV の検査](apps/delimited-check/README.md)、[GTFS の駅構内点検](apps/gtfs-pathway-audit/README.md)、[承認済み配布ファイルの照合](apps/tree-content-audit/README.md)
- [アプリ一覧](apps/)・[標準ライブラリ](mizume/stdlib/README.md)

## 現在できること

型付きの構造操作で関数・分岐・ループを編集し、検証済みの SPG からネイティブ成果物を生成できます。ファイル処理 CLI の構築、既存 C ライブラリとの連携、公開契約を引き継ぐ改訂を研究しています。エージェントとの接続手順、仕様、評価結果は文書一覧から辿れます。 [文書一覧](docs/README.md)・[評価結果と適用範囲](docs/research/EVALUATION.md#開発方式の判定)

## ライセンス

Mizume 本体は [Apache-2.0](LICENSE) です。第三者由来のコードと資料には各出典の利用条件が適用されます。
