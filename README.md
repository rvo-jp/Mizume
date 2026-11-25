# Coctra

**Beyond Programming Languages.**

人が自然言語で伝えた要求からソフトウェアを構築・保守する際に、LLM が読む情報、行う判断、送る編集を減らす開発基盤です。プログラムは意味グラフ（SPG）として保存され、Construction Kernel の構造操作を通じて編集されます。

Coctra は、モジュール、関数、型付き変数、局所配列、バイトバッファ、分岐、ループを扱います。JSON Lines の操作で型付き Hole、トランザクション、構造差分、診断を利用でき、macOS arm64 向けにファイル入出力のあるネイティブ実行ファイルを生成できます。モジュールの公開関数には独立した C ABI を宣言でき、既存の C プログラムから呼べる [動的ライブラリ](docs/DESIGN.md#c-から呼べる動的ライブラリ) を生成できます。実装に結びつく要求と、公開関数の入力・戻り値、コマンドの終了コード・出力ファイルの受け入れ条件を SPG に保存できます。

Codex CLI では、標準 MCP を通じてファイル処理 CLI を新規構築し、別セッションで仕様変更と回帰修正を行うところまで実測しました。Claude Code は MCP サーバーへの接続を確認済みで、認証後の構築・保守の比較は未実施です。 [接続手順](docs/AGENT_INTEGRATION.md)・[Codex の三方式比較](docs/RLE_BENCHMARK.md#公開ポリシー契約での再計測)

API の継続保守では、同じエージェントが成熟した Rust・C++ のツールを使う場合に比べ、導入を含む仕事と費用を大幅に減らすことを目指しています。呼び出し数（2・32・200）と無関係な関数数（0・200）を変えた公開 API 移行を、Codex の 180 セッションで測定しました。全方式が初回移行に 30/30 組成功し、別セッションでの回帰修正まで合格したのは Coctra 30/30、Rust 30/30、C++ 26/30 組でした。最大規模での Coctra の累積入力中央値は 354,015 トークン（Rust 比 101.9%、C++ 比 107.0%）で、試行前に登録した両対照比 30% の目安には届きませんでした。 [規模別の判定と再採点](docs/API_MIGRATION.md#6-規模を通じた公開-api-移行の判定)

Unicode の書記素境界では、公開規則から 4 版のネイティブ実装を生成しました。Unicode 16.0 の上流互換版は旧 C 利用側の 4 負荷で実行時間・常駐量の基準を満たしています。同じ生成器を使う Rust・C++ も 3 回の版更新を自動化でき、この課題からエージェント費用の優位性は確認できていません。 [全分類・互換性・性能・更新の検証](docs/UNICODE_MAINTENANCE.md#不変表での生成と既存グラフの更新)

6 個の保存例から既知の回帰を復旧する比較では、修復導入前後の Coctra・Rust・C++ が各 5/5 回成功しました。一操作修復を選んだのは導入後の 1/5 回で、入力中央値は導入前の 130,179 から 131,016 トークンになりました。現行版では一意な修復候補と実行可能な操作を検証結果に含めています。この案内によるエージェントの費用改善は未測定です。 [全試行と再採点](docs/API_MIGRATION.md#一操作修復の発見率と復旧費用)

第三者ライブラリの例では、xxHash 0.8.0 の一括ハッシュ関数 `XXH32` を SPG から直接生成し、上流の C 利用側を再リンクせずに 480 入力で照合しました。保存例の回帰を Git の祖先から修復する操作を追加し、参照版を指定しない Codex の試行で 4/4 回選ばれました。累積入力中央値は旧版から 15.2% 減りました。同じ故障は Rust・C++ とも通常の Git の差分と外部試験で自動修復できました。 [外部からの直接置換](docs/API_MIGRATION.md#同じ利用側で-xxh32-を直接置換する)・[参照版の自動選択と標準 Git との比較](docs/HISTORY_RECOVERY.md)

現行の Kernel は、保存した互換方針を後のセッションで適用し、曖昧な候補を見分ける入力やその期待値を旧版から求めます。一意な回帰修復は、ほかの変更と同じトランザクションで確定できます。XXH32 の二回帰では 48 の候補から 2 件を選び、Rust・C++ でも事前に用意した Git とカバレッジのスクリプトで同じ修復を得ました。独立した実プロジェクトでの導入・保守費用の比較は今後の検証です。 [現行の検証](docs/HISTORY_RECOVERY.md#故障を-git-に保存する前に直す)・[次の比較条件](docs/EVALUATION.md#確定前の検証修復で測る作業)

状態を持つソフトウェアの保守では、元データが残る注文集計と、元データを破棄した後の集計移行を調べています。後者については、保存済みの整数カウンターから変換式を求めるか、移行不能を示す二つの履歴を返す研究用ツールを実装しました。既存ライブラリでも解ける範囲と照合し、累積入力の優位性は未実証です。 [再現手順と採用判断](docs/STATEFUL_MAINTENANCE.md)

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

### 実行時入力と配列

[配列を使う集計例](examples/tally.jsonl) は、選んだ区分のカウントを更新した結果を返します。入力は区分番号、増分、有効化フラグです。最初の再現手順で作った `demo_dir` に別の SPG として追加できます。

```sh
(
  cd "$demo_dir" || exit 1
  "$repo/target/debug/coctra" session tally.spg.json < "$repo/examples/tally.jsonl"
  ./tally 1 7 true
  printf 'tally exit: %s\n' "$?"
)
```

保存済みの 6 入力が `verify` で検証され、上の直接実行は終了コード 21 を返します。

### TSV ファイルの集計

[TSV 集計の構造操作](examples/tsv.jsonl) は、可変長のファイルを読み取り、区分ごとの集計結果を出力ファイルに発行します。構造操作で作成したグラフを保存し、正常・異常経路の 5 条件を `verify` で確認します。

```sh
(
  cd "$demo_dir" || exit 1
  "$repo/target/debug/coctra" session aggregate.spg.json < "$repo/examples/tsv.jsonl"
  printf 'A\t4\nB\t5\nA\t3\n' > input.tsv
  ./aggregate input.tsv output.tsv
  cat output.tsv
  python3 "$repo/benchmarks/tsv.py" ./aggregate --task tsv-sum --stage change
)
```

`output.tsv` には `A` が 7、`B` が 5、`C` と `D` が 0 の 4 行が出力されます。 [比較仕様](docs/TSV_BENCHMARK.md)

16 進デコーダーの例では、バイナリ出力を生成する CLI を構築し、大文字入力への対応と上限値の回帰からの復旧を再現できます。 [構造操作の再生](docs/HEX_BENCHMARK.md#構造操作での再現)

ランレングス展開の例では、バイナリを最大 8 MiB まで展開し、上限を超えた場合は既存の出力ファイルを保持します。 [再生手順と比較結果](docs/RLE_BENCHMARK.md)

バイト頻度表の例では、入力の各バイトの出現回数を TSV に集計し、並び順の仕様変更とサイズ上限の回帰修正を構造操作で再生できます。反復形式を使える版での Codex の追試では、Coctra・Rust・C++ が各 3 回完走し、Coctra はこの課題の開発時間と実行性能の事前基準を満たしました。 [再生手順・初回比較・追試結果](docs/HISTOGRAM_BENCHMARK.md)

## 文書

- [ビジョンと設計原則](docs/VISION.md)
- [アーキテクチャ](docs/ARCHITECTURE.md)
- [SPG と構造編集の設計](docs/DESIGN.md)
- [既存エージェントとの接続](docs/AGENT_INTEGRATION.md)
- [構造操作プロトコル](docs/PROTOCOL.md)
- [先行技術と設計判断](docs/RESEARCH.md)
- [実証と比較評価](docs/EVALUATION.md)
- [作業状況](TODO.md)
