# 先行技術と設計判断

| 一次資料 | Coctra への適用 |
| --- | --- |
| JetBrains [MPS の基本概念](https://www.jetbrains.com/help/mps/basic-notions.html) と [Projectional Agent Toolkit](https://www.jetbrains.com/help/mps/mps-projectional-agent-toolkit.html) | 包含木、参照、派生ビュー、エージェントによる構造編集を組み合わせた実例。Scope と参照候補を構造 API が返す考え方を利用する。 |
| Omar ほか [Hazelnut](https://doi.org/10.1145/3093333.3009900) と [Live Functional Programming with Typed Holes](https://arxiv.org/abs/1805.00155) | 型付きの未完成状態と編集の意味論を分離できる。初期実装は明示的な式 Hole と周辺の型検査を採り、Hole を含む実行と自動変換は範囲外とする。 |
| Alur ほか [Syntax-Guided Synthesis](https://people.csail.mit.edu/rishabh/papers/sygusFMCAD13.pdf) | 仕様と候補空間を分ける。小さな Hole の候補を型・スコープで絞り、決定可能な制約断片が揃えばソルバーを比較する。 |
| Ernst ほか [Dynamically Discovering Likely Program Invariants](https://homes.cs.washington.edu/~mernst/pubs/invariants-tse2001-abstract.html) | 実行で観測した関係を仕様の候補として扱い、変更後の反例を調べる。製品判断に使う場合は、以前のデータへの適合と製品側の承認を区別する。 |
| Jha ほか [Oracle-Guided Component-Based Program Synthesis](https://www2.eecs.berkeley.edu/Pubs/TechRpts/2010/EECS-2010-15.html) | 複数の合格実装を区別する入力を求め、期待する挙動の回答で候補を絞る。Coctra の研究では公開されていた旧版の編集を候補にし、少数の観測から判定できる範囲を後の製品修正で検査する。 |
| Yang ほか [SWE-agent](https://arxiv.org/abs/2405.15793) と Kim ほか [CODESTRUCT](https://arxiv.org/abs/2604.05407) | エージェント向けの編集単位、検証前後の失敗、トークンコストを比較する動機になる。後者の報告は既存ソースの AST を使う実験であり、SPG の効果は独立に測定する。 |
| [Salsa](https://github.com/salsa-rs/salsa/blob/master/book/src/overview.md) | 入力変更と派生計算を分ける。依存が動的に増える場合の再計算基盤の候補。 |
| [LLVM Language Reference](https://llvm.org/docs/LangRef.html) と [Cranelift IR](https://github.com/bytecodealliance/wasmtime/blob/main/cranelift/docs/ir.md)、[Object backend](https://github.com/bytecodealliance/wasmtime/blob/main/cranelift/docs/index.md) | 型付き SSA とネイティブ生成を再利用できる。双方向の編集プロトコルと要求追跡は SPG 側に置く。 |
| [Cyclone の領域と資源管理](https://homes.cs.washington.edu/~djg/papers/CS-TR-4514.pdf)、[Oxide](https://www.ccs.neu.edu/home/amal/submitted/oxide.pdf)、[Go の GC ガイド](https://go.dev/doc/gc-guide) | 領域、別名制御、GC の違いを比較する。MVP における選択と将来の評価軸は [具体設計](DESIGN.md#メモリと効果) に記す。 |

包含木を持つ方式には順序、スコープ、一意な所有元を扱いやすい利点がある。構文モデルと意味モデルを別々の正本にすると変更の同期が必要になる。全ての辺を同等に扱うグラフでは共有と差し替えの自由度が高い一方、文の順序や再帰を許す辺の区別を別途定義することになる。Coctra の初期 SPG は、構文解析を前提にしない単一の意味モデルに、型で区別した包含辺と参照辺を持たせる。

バックエンドは macOS arm64 の環境で利用できる LLVM と [Clang ドライバ](https://clang.llvm.org/docs/CommandGuide/clang.html) を使う。LLVM の C API や Rust バインディングには導入・ABI 互換性のコストがあり、Cranelift のオブジェクト生成には別の依存とリンク工程が必要になる。LLVM IR の直列化を採用すると依存が少なく、最適化とリンクをその環境で検証できる。IR の文字列は一時的な派生物で、ユーザーやエージェントが編集するソースを必要としない。複数ターゲットやコンパイル時間が課題になれば、同じ SPG 入力で Cranelift を比較する。
