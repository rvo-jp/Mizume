# 先行技術と設計判断

| 一次資料 | Coctra への適用 |
| --- | --- |
| JetBrains [MPS の基本概念](https://www.jetbrains.com/help/mps/basic-notions.html) と [Projectional Agent Toolkit](https://www.jetbrains.com/help/mps/mps-projectional-agent-toolkit.html) | 包含木、参照、派生ビュー、エージェントによる構造編集を組み合わせた実例。Scope と参照候補を構造 API が返す考え方を利用する。 |
| Omar ほか [Hazelnut](https://doi.org/10.1145/3093333.3009900) と [Live Functional Programming with Typed Holes](https://arxiv.org/abs/1805.00155) | 型付きの未完成状態と編集の意味論を分離できる。初期実装は明示的な式 Hole と周辺の型検査を採り、Hole を含む実行と自動変換は範囲外とする。 |
| Alur ほか [Syntax-Guided Synthesis](https://people.csail.mit.edu/rishabh/papers/sygusFMCAD13.pdf) | 仕様と候補空間を分ける。小さな Hole の候補を型・スコープで絞り、決定可能な制約断片が揃えばソルバーを比較する。 |
| Ernst ほか [Dynamically Discovering Likely Program Invariants](https://homes.cs.washington.edu/~mernst/pubs/invariants-tse2001-abstract.html) | 実行で観測した関係を仕様の候補として扱い、変更後の反例を調べる。製品判断に使う場合は、以前のデータへの適合と製品側の承認を区別する。 |
| Jha ほか [Oracle-Guided Component-Based Program Synthesis](https://www2.eecs.berkeley.edu/Pubs/TechRpts/2010/EECS-2010-15.html) | 複数の合格実装を区別する入力を求め、期待する挙動の回答で候補を絞る。Coctra の研究では公開されていた旧版の編集を候補にし、少数の観測から判定できる範囲を後の製品修正で検査する。 |
| Serrano ほか [SPINFER](https://www.usenix.org/conference/atc20/presentation/serrano) | C の変更前後の例から Coccinelle の意味パッチを推論する。次の費用比較では従来方式にも例からの規則生成を許し、Coctra 固有の利得は未見の例外判定・要求の対応づけ・後続の修正で残る費用から検証する。 |
| Yang ほか [SWE-agent](https://arxiv.org/abs/2405.15793) と Kim ほか [CODESTRUCT](https://arxiv.org/abs/2604.05407) | エージェント向けの編集単位、検証前後の失敗、トークンコストを比較する動機になる。後者の報告は既存ソースの AST を使う実験であり、SPG の効果は独立に測定する。 |
| [Salsa](https://github.com/salsa-rs/salsa/blob/master/book/src/overview.md) | 入力変更と派生計算を分ける。依存が動的に増える場合の再計算基盤の候補。 |
| [LLVM Language Reference](https://llvm.org/docs/LangRef.html) と [Cranelift IR](https://github.com/bytecodealliance/wasmtime/blob/main/cranelift/docs/ir.md)、[Object backend](https://github.com/bytecodealliance/wasmtime/blob/main/cranelift/docs/index.md) | 型付き SSA とネイティブ生成を再利用できる。双方向の編集プロトコルと要求追跡は SPG 側に置く。 |
| [Cyclone の領域と資源管理](https://homes.cs.washington.edu/~djg/papers/CS-TR-4514.pdf)、[Oxide](https://www.ccs.neu.edu/home/amal/submitted/oxide.pdf)、[Go の GC ガイド](https://go.dev/doc/gc-guide) | 領域、別名制御、GC の違いを比較する。MVP における選択と将来の評価軸は [具体設計](DESIGN.md#メモリと効果) に記す。 |

包含木を持つ方式には順序、スコープ、一意な所有元を扱いやすい利点がある。構文モデルと意味モデルを別々の正本にすると変更の同期が必要になる。全ての辺を同等に扱うグラフでは共有と差し替えの自由度が高い一方、文の順序や再帰を許す辺の区別を別途定義することになる。Coctra の初期 SPG は、構文解析を前提にしない単一の意味モデルに、型で区別した包含辺と参照辺を持たせる。

バックエンドは macOS arm64 の環境で利用できる LLVM と [Clang ドライバ](https://clang.llvm.org/docs/CommandGuide/clang.html) を使う。LLVM の C API や Rust バインディングには導入・ABI 互換性のコストがあり、Cranelift のオブジェクト生成には別の依存とリンク工程が必要になる。LLVM IR の直列化を採用すると依存が少なく、最適化とリンクをその環境で検証できる。IR の文字列は一時的な派生物で、ユーザーやエージェントが編集するソースを必要としない。複数ターゲットやコンパイル時間が課題になれば、同じ SPG 入力で Cranelift を比較する。

## 変更例から候補空間を得るための対照

Chromium の規則更新では、研究側が編集可能な定義と規則ファイルの対応を指定した。次の仮説は、変更された値がどの要求に由来するかを Kernel が追跡し、同じ判断に参加する処理全体で、古い値の読み直しと正当な別用途とを区別すること。候補空間を案件ごとに人が与える費用と、従来のコンパイラで同じ追跡を行う費用を含める。

例から変換を推論する既存対照に SPINFER がある。論文の難例 40 群では、一部ファイルから推論して残りのファイルに適用した精度が平均 86%、再現率が平均 49%。2018 年の抽出例 40 群では同じ評価が平均 87%、62%。評価単位は制御フローグラフの変更で、実行時の正しさや LLM 入力ではない。論文の CPU 周波数 API の例では学習例にない引数の種類と、例中に共通する余分な制約が適用漏れにつながった。Coctra の対照にも変更例、旧実装の定義、同等の解析と一括編集を許す。 [SPINFER の評価方法と失敗例（4 節）](https://www.usenix.org/system/files/atc20-serrano.pdf)

CPU 周波数の設定に実在する別の変更列がある。上流の最初の変更は 1 ファイルで上下限の更新手順を変えた。後の修正は周波数表を検索する補助関数が以前の上下限を直接読む箇所に対応し、4 ファイルで引数を伝播した。既に修正内容を確認した Linux は開発対象に限る。次の調査では後のパッチの編集リストを生成器に与えず、その親リビジョンで設定予定値を使うべき呼び出しと、通常の現在値を使う経路を区別できるか検査する。構造的な検査・対照の静的解析で消える作業を除き、なお移行と後続保守の費用差が説明できた場合だけ、独立評価用プロジェクトを選定する。 [最初の変更](https://github.com/torvalds/linux/commit/7491cdf46b5cbdf123fc84fbe0a07e9e3d7b7620)・[後続の修正](https://github.com/torvalds/linux/commit/b79028039f440e7d2c4df6ab243060c4e3803e84)
