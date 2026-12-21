# アーキテクチャ
<!-- authority: agent -->

## 必要な責務

人とエージェントは製品の振る舞いと許容する例外を決める。Construction Kernel はその条件を構造編集と検証に適用し、追加の判断が必要な箇所を示す。CLI と MCP は共通の操作を公開し、次の判断に必要な事実を投影する。ネイティブ生成は、構造を検査したグラフから検証用または発行用の成果物を作る。

Mizume の実装形態を決める前に、継続保守で必要な四つの責務を置く。

| 責務 | 最小の要件 | 現行の実装 |
| --- | --- | --- |
| 対象と意図を保存する | 版をまたいで同じ公開境界や要求を識別し、要求と実装の対応を復元できる。 | 安定 ID を持つ `.spg.json` の SPG と Git の履歴。 [SPG の設計](DESIGN.md#spg) |
| 変更候補を組み立てる | 基準版から適用先を特定し、機械的な変更を伝播させ、人の判断が必要な選択を示す。 | `apply` の一括編集と作業版。定数の引数化などの構造変換は同じ SPG 上で動く。 [定数の引数化](PROTOCOL.md#定数からの引数抽出) |
| 候補の保証を確かめる | 版、型、参照、保持条件を検証する。静的に証明した条件、実行例で確認した条件、未確認の条件を区別する。 | 構造検査、変更レビュー、全入力の同値性検査、保存例によるネイティブ検証。 [検証の観測範囲](AGENT_INTEGRATION.md#変更範囲と検証状況を確認する) |
| 変更を確定し、必要な成果物を発行する | 他の編集と競合した候補を拒否し、発行する成果物を検証した候補に結び付ける。 | SPG を原子的に置き換える。LLVM IR と Clang で成果物を作る。発行名が競合した場合は、保存済みの版と発行失敗を応答で示す。 [発行と事前検証](PROTOCOL.md#確定前に発行候補を比較する) |

## 白紙からの設計判断
<!-- authority: agent -->

- **正本をどこに置くか。** 既存コードと意味索引の組でも、参照元の探索や一括変更を実現できる。SPG の利点を検証するには、ソース由来の索引でも、型が同じ別の実装への対応付け、保存要求の引き継ぎ、確定の原子性を同じ条件で扱えるか比べる。独自の言語意味論とネイティブ生成を研究する経路では、意味構造を直接保存することで、解析と再投影の往復を省ける。
- **変更をどう記録するか。** 操作列を正本にすると、判断の過程を再現しやすい。変更規則を更新しても過去の結果を保つ仕組みが要る。現行は検証したスナップショットを保存し、履歴に Git を使う。変更の由来が後続の判断に必要な場合は、その判断の根拠を版に結び付ける。 [分岐間の同一性](BRANCH_MERGE.md)
- **検証をどこに置くか。** 通常の発行と候補を比較する発行は、候補を組み立てる経路が異なる。候補の検証、承認済み成果物との照合、発行結果の作成は共有できる。基準版の照合、外部検査、保存、既存出力を上書きしない発行にはそれぞれ異なる失敗条件がある。確認できた事実を候補と結び付け、呼び出し側で同じ条件を組み立て直す箇所を減らす。
- **機能をどの粒度で足すか。** 新しい利用例を一つずつ専用ツールにすると、エージェントが選ぶ操作と検証経路が増える。同じ構造変換、候補選択、契約検証で扱える例は、それぞれの規則を組み合わせる。新しい規則は、入力、適用条件、拒否時に返す根拠を確認できる場合に追加する。 [評価条件](EVALUATION.md#開発方式の判定)

## 現行の処理系
<!-- authority: agent -->

### エージェントの判断に必要な情報

CLI と MCP は同じツール処理に接続する。継続接続のグラフ、カタログ、保持した発行候補は、処理系のエージェント用セッションが管理する。MCP は通信と初期化を担当し、単発の CLI 呼び出しではセッションに保持する操作を拒否する。ファイル発行や配布準備を行う `xtask` は公開 CLI を使う。 [セッションの実装](../mizume/src/agent/session.rs)

エージェントは `overview` で公開署名・保存要求を調べ、必要な実装や参照元を `nodes` で取得する。照会が示す参照元と影響分析は、SPG の同じ辺の定義を使う。MCP と CLI はツールカタログを共有し、ノード・編集操作と `apply`・`deliver` の入力項目を Serde の受理型から生成する。カタログは詳細度に応じて編集の定義を投影し、要求内の項目の組み合わせを示す。実行時は、編集中の状態、対象の参照、ホストから供給される発行条件を検証する。`describe` のノード一覧も同じ構造情報を参照する。JSON Lines は作業版を段階的に検証する手順の再現に使う。 [入出力の例](AGENT_INTEGRATION.md)・[辺の定義](../mizume/src/model.rs)・[カタログ](../mizume/src/agent/catalog.rs)

要求の縮約表示は、通常のシリアライズからバイト入力とファイルの内容を除いてサイズを添える。確定版や作業版と試験データを共有し、表示のために内容を複製する必要をなくす。戻り値の保存例は、構造編集・履歴復旧・ネイティブ観測で同じ生成処理を使う。 [縮約表示](AGENT_INTEGRATION.md#mcp-ツール)・[保存例の生成](../mizume/src/model.rs)

### 保存と発行の確定条件

Kernel は、作業版とその再開時に使う検査条件を一緒に保持する。保存に失敗した場合も作業版と条件を復元し、発行候補の取り出しは、保持中の条件がない作業版を対象にする。編集の検証で得た観測は確定に成功してから新版に結び付ける。 [作業版の管理](../mizume/src/kernel.rs)・[失敗からの再開](AGENT_INTEGRATION.md#失敗した編集の再開)

`apply` は編集を作業版に適用し、構造やその編集に指定した条件を検証して確定する。Kernel が保存例を実行し、必要なら確定版を基に修復候補を検査する。修復候補は、証明と変更条件を確認し、保存できたときに確定する。CLI と MCP は検証結果を操作の応答に組み込む。`apply` と通常の `deliver` は、作業版に編集を適用し、編集位置付きの診断と受領記録を作る処理を共有する。候補比較も同じ編集位置を診断に使う。`deliver` は発行担当の方針を固定してから、候補の承認済み条件と成果物を検証する。正式発行では SPG の保存後に、照合したバイト列を指定先へ配置する。事前検証は候補の版と成果物のハッシュを返す。同じ接続で保持する場合は、検証に使った候補と成果物を後続の発行要求に引き継ぐ。 [発行の実装](../mizume/src/agent/delivery.rs)・[成果物の状態](AGENT_INTEGRATION.md#検証した成果物を発行する)

### 発行候補の構造解析

構造・型・参照の検査は `CheckedGraph` から利用する。ノード表と形式・入口・次の割当番号が同じ版は、成功した解析を共有する。ノード表は最初の編集で分離し、その作業版の解析と参照索引を破棄する。構造的に有効でも残り得る Hole、未解消の委譲やファイル作用も解析に含む。旧版との遷移、照会専用の Hole 候補、保存例の実行と承認を伴う証明は必要な時点で別に検証する。

承認版との比較、共有ライブラリの観測、事前検証のハッシュは、確定後のリビジョンと追跡 ID を持つ同じ候補を参照する。必要な場合に一度組み立てる。初期の候補共有の計測はコミット `5442af84` の `docs/measurements/release-snapshot/results.json` と `benchmarks/migration/release_snapshot.py` で参照できる。 [通常発行の解析](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/release-analysis/results.json)

候補比較用の個別の受け渡しを、ノード表で解析を共有する実装に置き換えた。独立関数2万件の発行では、旧例の再実行を伴う全体解析が実行ファイルで5→3回、動的ライブラリで4→3回、既存版の再発行では両方で2→1回だった。macOS arm64、各5回の中央値は、旧例を再実行する実行ファイルで868→809 ms、実行ファイルの再発行で338→314 ms。通常発行は解析回数が同じで、時間差は実行ファイルで約4 ms、動的ライブラリで約1 msだった。すべての成功応答、拒否診断、SPG とバイナリのハッシュを照合した。 [全試行](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/shared-structural-check/results.json)・[候補比較だけで解析を共有した時点の結果](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/release-comparison-structure/results.json)・[当時の事前検証と発行のハッシュ](https://github.com/rvo-jp/Mizume/blob/374011c5b79121a5510be342978ac92ebe6b1f3a/docs/measurements/release-comparison-structure/fingerprints.json)

再計測は基準版 `b9fdf51` と変更版を [release_analysis](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/release_analysis.py)（当時の引数 `/path/to/baseline /path/to/candidate --functions 20000 --repetitions 5`） に渡す。型チェックの増分化では、変更ノードの包含先や変更したシグネチャの参照元だけを再検査できるか、全体検証と照合する。 [ネイティブ観測と証明を再利用する条件](PROTOCOL.md#同じセッションで検証結果を再利用する)

同じ候補の結果同値条件と事後条件は、完全な Git コミット ID が一致する基準版の読み込みと、候補に対する識別子の対応付けを共有する。事後条件が参照しない基準版は、その検査を始める前に解放する。基準版が異なる条件はそれぞれを読み、検査結果も条件ごとに判定する。 [共通の読み込みと検査](../mizume/src/review/proofs.rs)

macOS arm64 で約6万ノードの SPG を開いて `verify` を実行した。同じコミットを使う条件では Git オブジェクトの読み込みが2→1回、各8回の実時間中央値は280.9→177.7 msだった。別コミットを使う対照では2回のまま、277.2→277.4 ms。最大常駐量の中央値は約44 MiBで、検証応答と SPG は一致した。基準版 `6684daf` と変更版 `20fb978` の Release ビルドを [shared_proof_baselines](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/review/shared_proof_baselines.py)（当時の引数 `BASELINE CANDIDATE --functions 20000 --repetitions 8`） に渡して再計測できる。 [各試行](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/shared-proof-baselines/results.json)

呼び出しの合成や履歴からの修復では、候補を比較する一回の要求内で、最初に読み込んだ承認版を再利用する。候補ごとにその版と割当 ID を照合し、必要な証明と反例のネイティブ検査を実行する。修復の三つの回帰試験では、参照先の Git blob 6件は同じで、読み込みの合計が26回から16回になった。

macOS arm64 で約6万ノードを使った各8試行の中央値。候補8件では承認済み Git オブジェクトの読み込みが9→2回、所要時間は7,555→6,590 msだった。候補1件では読み込みは2回、342→347 ms。いずれも最大常駐量は約45 MiB。完了応答と確定版の SHA-256 は一致し、選んだ実装を C 公開入口から実行して結果を確認した。 [各試行](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/shared-proof-baselines/synthesis.json)

基準版と変更版の Release ビルドを指定して再計測できる。

当時の再現コードを参照する。 [synthesis_proof_baselines](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/review/synthesis_proof_baselines.py)

空のスカラー転送関数では、承認版との違いを示す入力が見つかったとき、残る転送先を一回のネイティブビルドでまとめて実行できる。同じ反例で不一致を確認した候補を除き、残った候補の全入力の検証を行う。反例で同じ結果を返す別の不正な候補と、証明の対象外となるループを個別に確認した。 [回帰試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/compatibility/test_call_synthesis.py)

承認版の読み込みを共有する両処理系を、約6万ノード、各8試行で比較した。8候補では個別の同値性検査が8→2件、Clang のビルドが14→3回、中央値は6,666→1,747 ms。1候補では380→401 ms、両方とも Clang の追加起動は0回。8候補で最大常駐量は約45 MiB、確定 SPG の SHA-256 と公開 C 関数の結果は一致した。比較スクリプトには `--shared-counterexample` を付ける。 [各試行](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/shared-proof-baselines/synthesis-counterexample.json)

#### 本体を変更した関数だけ型検査する試作

宣言・署名・モジュール所属を維持した編集では、全体を構造検査する際に、変更を含む関数を集めた。その関数と、更新関数の内部まで調べるファイル畳み込みの型検査を実行する。基準に Hole がある場合や宣言を変更した場合は全体を型検査する。作用や保持された関係の検査も従来どおり実行する。

10種類の変更で、応答と保存済み SPG が一致した。通常の編集、式の挿入・削除、Hole の導入を受け入れ、型の不一致、参照の欠落、別関数に導入した再帰による畳み込みの制約違反などを従来と同じ診断で拒否した。

| 同じ接続の確定操作 | 全体の型検査 | 関数を絞った型検査 |
| --- | ---: | ---: |
| 約6万ノードで8回 | 276.2 ms | 267.4 ms |
| 約24万ノードで8回 | 1,156.7 ms | 1,055.5 ms |
| ID がまばらな約1.8万ノードで8回 | 124.5 ms | 130.6 ms |

macOS arm64 で各7回の中央値。接続開始、全体構造検査、SPG の保存を含む。型検査だけを絞る実装は、この差と非局所の型検査を特別扱いする保守費用を踏まえて本体へ取り込まなかった。次の比較では全体保存を省ける構成を使い、保存と検証が占める時間を分ける。 [全試行](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/local-body-checks/results.json)

ローカル研究ブランチ `research/local-body-type-checks` の `28c1f93` で、二つの処理系を [scoped_checks](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/review/scoped_checks.py)（当時の引数 `/path/to/baseline/mizume /path/to/patched/mizume --repetitions 7`） に渡す。

### SPG のノードが占めるメモリ

Rust の列挙型では、整数ノードも最大の変種と同じ大きさの領域を使う。保持要求にだけ入る呼び出し範囲、引数伝播、ファイル試験の三つを、実際に存在する場合だけ別に確保する。macOS arm64 の Rust 1.96.1 では、`Node` が432バイトから304バイトになった。

初期計測の60,001ノードの編集では最大常駐メモリの中央値が106.1→84.2 MiBだった。試験数を変えた測定も同じ応答・保存済み SPG で照合した。 [各試行と処理系のハッシュ](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/graph-node-memory/results.json)

ファイル処理の出力設定が増え、後の実装では出力を持たないノードも544バイトを使っていた。出力を持つ場合だけ設定を別に確保すると、`Node` は304バイトになった。保存形式、ID参照、実行時のCとの受け渡しには同じ表現を使う。macOS arm64で処理系を交替し、連続IDは各7回、まばらなIDは各5回を比較した。応答と確定済みSPGは一致した。以下はプロセス起動を含む中央値。 [ソース・各試行・処理系のハッシュ](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/fold-file-layout/results.json)

| 約60,000ノードの操作 | 最大常駐メモリ | 実時間 |
| --- | ---: | ---: |
| 連続IDで整数一箇所を変更 | 39.8 → 25.0 MiB | 104.8 → 90.5 ms |
| 連続IDで一つの名前を照会 | 41.5 → 26.9 MiB | 64.0 → 58.1 ms |
| まばらなIDで整数一箇所を変更 | 49.1 → 29.9 MiB | 163.2 → 144.5 ms |

約24万ノードの編集も144.9→84.4 MiBだった。作った入力では小さいノードが大半を占める。出力設定を持つ実際のアプリを含む32件でも、発行したSPGと実行ファイルのハッシュが一致し、各方式で保存条件446件を確認した。出力を持つノードごとに一回の追加確保が発生する。実行ファイルの性能とは別の計測。 [再現用の測定器](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/graph_memory.py)

ノード表は確定版、作業版、発行候補で共有する。表をIDの1,024件分の区間に分け、作業版では変更した区間だけを複製する。各区間には割り当て済みノードだけを格納し、新しい区間の容量は1件から始める。SPG の保存と照会には従来と同じID順と形式を使う。ノードを挿入・変更する時点で、作業版の構造解析と逆向き索引を破棄する。 [ノード表の実装](../mizume/src/model/node_table.rs)

macOS arm64 でノード表全体を複製していた処理系と、区間ごとに共有する処理系を各5回比較した。約6万ノードの測定では、応答、確定済み SPG、成果物、拒否診断が一致した。表の時間は処理系の起動と保存または発行を含む中央値。

| 条件 | 最大常駐メモリ | 実時間 |
| --- | ---: | ---: |
| 連続IDで整数一箇所を変更 | 84.3 → 24.6 MiB | 117 → 84 ms |
| 承認済み基準版を照合して実行ファイルを発行 | 126.9 → 46.2 MiB | 538 → 469 ms |
| IDを32,768ずつ空けたグラフで一箇所を変更 | 68.4 → 29.4 MiB | 127 → 122 ms |

IDがまばらなデータでは、別の測定で編集時間が118→125 msとなり、メモリの減少だけが両方で再現した。共有は同じプロセスが扱う版に適用される。変更を保存するときは SPG 全体を書き出す。 [密なグラフの編集](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/shared-node-pages/edits.json)・[まばらなグラフの照会と編集](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/shared-node-pages/sparse.json)・[発行](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/shared-node-pages/releases.json)

当時の再現コードを参照する。 [graph_memory](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/graph_memory.py)・[release_analysis](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/release_analysis.py)

表の基準版は `07c1df5`。表全体を共有する方式を導入した時点の比較も保存されている。 [全体共有を導入した時点の発行](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/shared-node-table/releases.json)・[編集](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/shared-node-table/edits.json)

公開関数の本体を別関数へ移す操作は、元の本体と戻り式にある仮引数の参照だけを付け替える。無関係なノードを可変で走査する経路をなくした。無関係な関数2万件と更新対象の呼び出し200件で、変更がまとまっている場合の最大常駐メモリは44.9→26.5 MiB、呼び出しが表全体に分散する場合は両方約44.9 MiBだった。応答と確定済み SPG を照合し、旧 API、新 API、先頭・末尾の呼び出し元をネイティブで確認した。計時の短縮は再測定で一定しなかった。 [まとまった変更](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/shared-node-pages/migration-clustered.json)・[分散した変更](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/shared-node-pages/migration-spread.json)

基準版 `24dec2f` と変更版を、[migration_pages](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/migration_pages.py)（当時の引数 `/path/to/baseline/mizume /path/to/mizume`） に渡す。分散した変更には `--spread` を加える。

### 作業版の差分計算

確定版と作業版で同じ不変のノード区間を参照している場合、その区間の比較を省ける。追加・削除・変更は共有していない区間から従来のID順で求める。別々に読み込んだ版は全区間を比較する。

約6万ノード、macOS arm64、各5回の計測で、一箇所を編集した作業版の差分を同じ接続で100回取得すると、中央値は連続IDで330→57 ms、まばらなIDで1,461→561 msだった。連続IDで差分が一回の場合は56→53 ms。応答と保存済み SPG は同じだった。変更を元に戻した場合、離れた区間にまたがる追加と削除、別ファイルの基準版も比較した。基準版 `c905d73` と変更版をビルドし、[draft_diff](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/review/draft_diff.py)（当時の引数 `/path/to/baseline/mizume /path/to/mizume`） を実行する。まばらなIDの計測には `--sparse` を加える。 [連続ID](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/shared-node-pages/diff.json)・[まばらなID](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/shared-node-pages/diff-sparse.json)

### 参照元と包含親の索引

確定版の参照元の照会と変更レビューの影響分析は、ノードの辺から作る同じ逆向きの索引を使う。照会は対象 ID とページ位置から参照元を選び、必要な場合だけ包含親のノードを返す。索引は必要になったときに作り、ノード表を共有する版で再利用する。ノード表を編集すると索引を破棄する。

macOS arm64 で、対象の呼び出し2,000件と無関係な関数5万件を含む SPG を使い、各方式を5回計測した。接続開始を含め、呼び出し元と包含親を100ページ取得する中央値は595→204 ms。最初の1ページだけの照会は、参照元のみで183→190 ms、包含親付きで188→191 msだった。100ページの最大常駐メモリは110.6→112.8 MiB。ページ本文は一致し、同じ接続で参照先を変更した後の照会とレビューも一致した。 [測定](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/incoming-index/results.json)・[再現コード](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/review/incoming_index.py)

API 移行では関数本体を走査して呼び出し元を集める。全体の逆向き索引を使う試作では、呼び出し1万件・無関係な関数1万件の初回移行が217→220 msとなり、メモリも約2.3 MiB増えた。参照の妥当性は、収録例とセッション試験の136版で参照先を未割当の ID に変えた6,597件がすべて拒否されたことを確認した。

ノード区間ごとに逆向きの索引を共有する試作では、6万ノードを12回編集しながら参照照会する中央値が454→402 msだった。対象への参照が40件の場合は423→404 ms。参照が2,000件の変更レビューは159→170 msになり、参照元を100ページ取得する時間は同程度だった。両方式の保存内容と応答は一致した。索引構築を省ける編集の効果と、影響分析が複数区間を探す費用を踏まえ、現行の索引を維持した。 [二種類の入力と全試行](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/incoming-index/paged-revisions.json)

### 名前と公開範囲の索引

同じ確定版では、関数の所属・公開範囲をノード表の解析から再利用する。名前を指定するときは、関数名、C シンボル、モジュール名を同じノード表から索引にする。名前で見つけた関数と C 公開入口には、モジュール、利用条件、ページ境界を適用する。名前の変更を確定すると、新しいノード表で照会する。構造編集でモジュール名を解決する処理も同じ索引を使う。 [名前の索引](../mizume/src/model/node_table.rs)・[改名後の照会の試験](../mizume/tests/session/mcp.rs)

既存のファイル作用の照会で、共有関数の呼び出し2,000件と無関係な関数2万件を含む74,017ノードを使った。macOS arm64、各8試行の中央値。接続開始から1件は78.2→86.5 ms、4件は82.6→85.7 ms、100件は198.8→101.4 ms。100件の最大常駐量は32.5→35.4 MiB。照会応答と保存済み SPG を照合した。最初の名前照会には索引を組み立てる費用が入り、同じ確定版の繰り返しで効果が出る。 [各試行](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/declaration-lookups/results.json)

当時の再現コードを参照する。 [effect_index](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/review/effect_index.py)

### ファイル作用の解析を共有する

保持条件の検査、公開 API の利用可否の照会、発行・変更レビューは、同じノード表のファイル作用と呼び出し元の解析を共有する。実行入口の出力確定条件もこの解析を使い、通常の標準出力・標準エラーの報告と、畳み込みの出力先を標準出力に切り替える経路を区別する。作用に渡されるパスの起点は必要なときに求め、同じノード表に保持する。API 応答でパスの起点を表示するかどうかは要求によって決まる。ノードを変更すると、作業版では解析を作り直す。確定前の修復で旧作用を参照する場合は、変更前の解析を保持して使う。

共有関数の呼び出し2,000件と無関係な関数2万件を含む74,017ノードで、API の照会結果を全件照合した。macOS arm64、各7回の中央値。接続開始から1件の照会が完了するまで69→67 ms、4件では83→70 ms、100件では586→177 msだった。100件の最大常駐メモリは32.8→32.6 MiB。パスを変更した後は利用可否と理由が更新され、次の不正な制約を拒否した後も同じ確定版を照会できた。 [各試行](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/shared-file-effects/results.json)・[再現コード](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/review/effect_index.py)

### ノードを1行ずつ書く保存書式

SPG 内のノードを1行に収め、割当元などの外側の構造は従来の整形を使う。macOS arm64 で約15万ノードの保存が14.7→9.9 MB、80万→15万行となった。同じ接続の12回の確定は各7回の中央値で1,113→1,102 ms、全体を再度開いて概要を返す時間は187→171 msだった。最初に各書式で書き出した後に計測し、確定応答、復元したグラフとそのハッシュ、整数ノード変更時の変更行2行を確認した。 [全試行](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/snapshot-node-rows/results.json)・[比較コード](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/snapshot_layout.py)

再現するには変更前と変更後の処理系をそれぞれビルドし、[snapshot_layout](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/snapshot_layout.py)（当時の引数 `/path/to/prior /path/to/node-rows`） を実行する。

## 永続化の試作
<!-- authority: agent -->

確定版を不変にする保存、差分・ノード区間の共有、局所読取り、検証済み成果物の回収の実験は [SPG の保存と発行の試作](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SPG_STORAGE.md) にまとめた。

## ネイティブ出力のアーキテクチャ
<!-- authority: agent -->

macOS の arm64・x86_64 では Clang に処理系のアーキテクチャを渡し、GNU/Linux では `aarch64-unknown-linux-gnu` または `x86_64-unknown-linux-gnu` を渡す。実行ファイル・オブジェクト・動的ライブラリ・静的アーカイブの生成、試験用ビルド、C ヘッダーの照合が同じターゲットを使う。外部の静的アーカイブはハッシュを固定する。OS ごとに別のアーカイブを使う場合も、共有依存の同じ ID に各ハッシュを登録できる。macOS のユニバーサル静的アーカイブはハッシュの確認後に該当部分を選ぶ。Linux は ELF のシンボル表を照合し、動的ライブラリに宣言済みの C シンボルだけを公開する。 [CRC32C の macOS 検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CRC32C_BENCHMARK.md#macos-の両アーキテクチャで依存を共有する)・[Linux の外部依存](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CRC32C_BENCHMARK.md#linux-aarch64-で既存の-c-利用側を使う)

macOS でアーカイブのシンボル検査に失敗した場合は、LLVM ビットコードリーダーを無効にしてネイティブのシンボル表を調べ直す。新しい LLVM の情報を含む Rust アーカイブでも、Mach-O の定義を持つシンボルを照合できる。ハッシュ、シンボルの照合、リンクとネイティブ試験は同じ発行条件で検査する。 [LLVM のシンボル検査オプション](https://llvm.org/docs/CommandGuide/llvm-nm.html)

同じ SPG と生成ヘッダーを四環境で照合した。実行ファイルは同じ終了コードを返した。既存の C 宣言でビルドした利用側は、動的ライブラリとオブジェクトの直接リンクの両方で4件の全幅結果を確認した。macOS x86_64 は Apple Silicon の Rosetta、Linux aarch64 は Debian 13 の仮想機、Linux x86_64 は同じ仮想機の QEMU ユーザーモードを使った。 [実行結果・ハッシュ](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/native-portability/artifacts/results.json)

静的アーカイブも、同じ SPG とヘッダーで四環境を検証した。各環境で再ビルドした `.a` のバイト列と SHA-256 が一致した。各アーカイブを独立した C の利用側にリンクし、4件の全幅結果を照合した。別の Mizume プロジェクトでもアーカイブをハッシュで指定して発行し、公開関数の64ビット境界を2件検査した。 [macOS の測定](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/native-portability/static-archives/macos.json)・[GNU/Linux の測定](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/native-portability/static-archives/linux.json)・[生成と依存指定](PROTOCOL.md#確定版の-c-公開関数を静的アーカイブにする)

両 OS のアーキテクチャ間で同じ SPG を読み込む検証は、固定版で再現できる。 [再現コード](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/portable_artifacts.py)

過去の C ABI の回帰試験では、macOS と GNU/Linux で同じ公開シンボル、旧利用側での再ロード、4 GiB 境界の読み書き、外部アーカイブの初期化と出力を照合した。GNU/Linux の境界試験では、触れるページだけの実メモリで試せるよう、疎な仮想領域を確保する。

当時の再現コードを参照する。 [test_byte_view](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_byte_view.py)・[test_native_library](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_library.py)・[test_native_archive](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_archive.py)

macOS のネイティブ検証では、個々の子プロセスの終了を OS のイベントで待つ。イベントを購読できない環境では、同じ期限で終了状態を確認する。macOS と Linux では検証を独立したプロセスグループで起動し、期限を超えるとグループを停止する。Rust 側の OS 呼び出しには `nix` の安全な API を使う。 [LZ4 の終了待ちの比較](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/LZ4_COMPATIBILITY.md#試験プロセスの終了を待つ時間)・[期限の検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/NATIVE_DEADLINES.md)

独立した中間表現（IR）は、Mizume 固有のメモリ安全性・効果・ABI の解析や複数バックエンドが必要になった段階で導入する。SPG の安定 ID は診断と要求の追跡に使い、最適化中の値の識別子はバックエンドに委ねる。Git の枝を統合する場合は、割当の同一性を保存して独立した追加や削除を検査付きで取り込める。遠隔の複数プロジェクトをまたぐ編集には、同一プロジェクトの識別や同期時の権限・競合処理の設計が残る。 [ローカル統合の範囲](BRANCH_MERGE.md)

メモリについては [具体設計](DESIGN.md#メモリと効果) を参照。
