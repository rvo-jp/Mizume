# Mizume
<!-- authority: agent -->

**Agent-native Programming Language**

Mizume は、AI エージェントによるプログラムの理解・構築・変更に特化した、構造ベースのプログラミング言語です。プログラムの正本は意味グラフ（Semantic Program Graph、SPG）で、型、関数、参照、受け入れ条件を構造化データとして保持します。エージェントは専用の Construction Kernel を介してプログラムを操作します。

SPG の保存形式とエージェント向けの操作インターフェースは、それぞれの用途に合わせて最適化できます。エージェントは Kernel に名前、型、参照など、次の判断に必要な情報を問い合わせます。対象を指定した構造的な変更命令を送ると、Kernel が影響する箇所を更新し、確定前に検証します。 [設計と操作の流れ](docs/ARCHITECTURE.md)

Research B では、エージェントと Kernel に適したプログラム表現・意味論を研究し、Rust・C++ と同等以上の開発能力を目指します。Research A では、機械的な構築作業を Kernel に移し、同等のソフトウェアの開発・保守にかかる総コストを大幅に下げることを目指します。その成果を通じて、Mizume が AI 時代の標準的なソフトウェア開発方式として定着することが長期目標です。 [ビジョン](docs/VISION.md)・[現在の開発計画](TODO.md#現在の長期研究目標)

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

発行時に依存モジュールの承認値と保存条件を照合し、実行ファイルと SPG を同じディレクトリに確定します。ビルド済み処理系を使う場合は `--mizume`、承認アーカイブを指定する場合は `--archives` を使います。アーカイブは処理系と同じ場所の `native-archives/` からも検出できます。 [開発手順](docs/DEVELOPMENT.md#日常の検査)

### 次に試す

- [Codex CLI と Claude Code で編集する](docs/AGENT_INTEGRATION.md#接続の設定)
- [作成・変更・回復の実行例](examples/README.md)
- [CSV・TSV の検査](apps/delimited-check/README.md)、[GTFS の駅構内点検](apps/gtfs-pathway-audit/README.md)、[承認済み配布ファイルの照合](apps/tree-content-audit/README.md)
- [アプリ一覧](apps/)・[標準ライブラリ](mizume/stdlib/README.md)

## 現在できること

- 型付きの構造操作で関数、配列、分岐、ループ、バイトバッファを編集できます。未完成の式は Hole で表現し、トランザクションで検証して確定します。 [SPG と構造編集](docs/DESIGN.md)
- Kernel は承認した出力条件と利用側の保存例から実装を補完できます。対応する純粋な関数では全入力を検証し、振る舞いに判断が残る場合は候補を区別する入力を返します。 [保存例を使った補完](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/INTEGER_HOLE_SYNTHESIS.md)・[互換性の検証と復旧](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SCALAR_COMPATIBILITY.md)
- macOS と GNU/Linux の arm64・x86_64 で、実行ファイル、動的ライブラリ、オブジェクト、静的アーカイブを生成できます。C の公開ヘッダーを SPG の署名から生成し、承認した旧ライブラリの観測を保持条件へ引き継げます。 [ネイティブ生成](docs/ARCHITECTURE.md)・[既存ライブラリとの連携](docs/AGENT_INTEGRATION.md#既存の共有ライブラリを承認済み契約で検査する)
- 変更レビューでは、Git 基準版から影響する公開境界と要求を辿ります。発行では互換条件と承認した改訂を照合し、事前検証で確認した成果物を発行できます。 [変更レビュー](docs/AGENT_INTEGRATION.md#変更範囲と検証状況を確認する)・[発行時の検証](docs/AGENT_INTEGRATION.md#検証した成果物を発行する)
- ファイルを一回読んで複数の結果を求める処理を構築し、同じ SPG を配布条件に合わせて発行できます。適用条件を証明できた処理は参照表や並列処理を使えます。 [発行設定と実測](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FILE_FOLD_SCHEDULE.md)
- ファイル処理 CLI を標準入出力で接続できます。出力ファイルの置換を実行入口の成功に結び付け、同じ入口で後続処理が失敗した場合は既存のファイルを保持できます。 [パイプの実例](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/STREAM_TRANSFORMATION.md#標準入出力で処理をつなぐ)・[出力の確定条件](docs/PROTOCOL.md#成功時に出力ファイルを置換する)
- Codex CLI で MCP を通じた構築、別セッションでの仕様変更、回帰修正を実証しました。Claude Code では MCP 接続を確認しました。 [接続手順](docs/AGENT_INTEGRATION.md)・[三方式の比較](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/RLE_BENCHMARK.md#公開ポリシー契約での再計測)

製品を構築・保守できる範囲と、その総コストを評価しています。Correctness（不正な変更の防止）と Reliability（継続保守での要求漏れ・回帰の防止）も個別に測ります。公開 API では契約条件を自動で引き継ぎ、後続変更の回帰や承認済み試験の消失を発行前に検出できました。Rust・C++ も、同じ旧例と検査手順を使った比較で同じ回帰を検出できました。既存の開発環境を含む総費用や、実プロジェクトでの欠陥流出率での優位性は未実証です。 [評価基準](docs/EVALUATION.md#中長期の採用基準)・[LZ4 の三方式比較](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/LZ4_COMPATIBILITY.md#公開ラッパーで契約を引き継ぐ)・[開発コストの比較](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/API_MIGRATION.md#6-規模を通じた公開-api-移行の判定)

## バージョン管理

処理系の版は `mizume/Cargo.toml` の `package.version` を正本とし、`mizume --version` と MCP の接続応答 `serverInfo.version` に同じ値を出します。リリースは、この番号と対応する注釈付き Git タグ `vX.Y.Z` でソースを固定します。ビルドや測定を再現するときは、番号に加えて正確な Git コミットを記録し、配布したバイナリは SHA-256 で照合します。

初期開発の `0.x.y` では、既存の使い方を保つ修正でパッチ番号を進め、公開機能を増やす場合や互換性を変える場合はマイナー番号を進めます。リリースノートには互換性の変更、移行方法、検証した対象環境を記載します。公開済みのタグと配布物は固定し、修正は次のリリースとして発行します。 [Semantic Versioning 2.0.0](https://semver.org/spec/v2.0.0.html)

SPG の `format` は保存形式の識別子です。旧版の読み込みや移行には保存形式と対応する処理系の両方を確認します。 `revision` は各プロジェクト内の確定順を示します。別の枝に同じ番号があり得るため、復元や発行の照合には Git コミットまたは確定版の SHA-256 も使います。MCP の `protocolVersion` は MCP の仕様の版を指します。承認版を参照する条件を再検証できるように、参照先の Git コミットも履歴からたどれる状態で保持します。 [確定版の照合](docs/PROTOCOL.md#構造操作プロトコル)

証明記録は処理系と Z3 のバイナリの SHA-256 に結び付きます。どちらかが変わったときは同じ SPG を再検証して証明記録を生成し直します。配布物の検査手順、確認した環境、成果物のハッシュを記録しています。 [証明記録の再生成](docs/PROTOCOL.md#承認したソルバーの結果を別のプロセスに引き継ぐ)・[配布と検証](docs/RELEASE.md)

## 文書

- [文書とリポジトリの案内](docs/README.md)
- [Codex CLI と Claude Code から使う](docs/AGENT_INTEGRATION.md)
- [比較ベンチマーク](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/README.md)・[研究事例](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/README.md)
- [未完了の作業](TODO.md)

## ライセンス

Mizume 本体は [Apache-2.0](LICENSE) です。第三者由来のコードと資料には各出典の利用条件が適用されます。
