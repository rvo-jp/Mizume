# 先行技術と設計判断
<!-- authority: agent -->

| 一次資料 | Mizume への適用 |
| --- | --- |
| JetBrains [MPS の基本概念](https://www.jetbrains.com/help/mps/basic-notions.html) と [Projectional Agent Toolkit](https://www.jetbrains.com/help/mps/mps-projectional-agent-toolkit.html) | 包含木、参照、派生ビュー、エージェントによる構造編集を組み合わせた実例。Scope と参照候補を構造 API が返す考え方を利用する。 |
| Omar ほか [Hazelnut](https://doi.org/10.1145/3093333.3009900) と [Live Functional Programming with Typed Holes](https://arxiv.org/abs/1805.00155) | 型付きの未完成状態と編集の意味論を分離できる。初期実装は明示的な式 Hole と周辺の型検査を採り、Hole を含む実行と自動変換は範囲外とする。 |
| Alur ほか [Syntax-Guided Synthesis](https://people.csail.mit.edu/rishabh/papers/sygusFMCAD13.pdf) | 仕様と候補空間を分ける。小さな Hole の候補を型・スコープで絞り、決定可能な制約断片が揃えばソルバーを比較する。 |
| Ernst ほか [Dynamically Discovering Likely Program Invariants](https://homes.cs.washington.edu/~mernst/pubs/invariants-tse2001-abstract.html) | 実行で観測した関係を仕様の候補として扱い、変更後の反例を調べる。製品判断に使う場合は、以前のデータへの適合と製品側の承認を区別する。 |
| Jha ほか [Oracle-Guided Component-Based Program Synthesis](https://www2.eecs.berkeley.edu/Pubs/TechRpts/2010/EECS-2010-15.html) | 複数の合格実装を区別する入力を求め、期待する挙動の回答で候補を絞る。Mizume の研究では公開されていた旧版の編集を候補にし、少数の観測から判定できる範囲を後の製品修正で検査する。 |
| Serrano ほか [SPINFER](https://www.usenix.org/conference/atc20/presentation/serrano) | C の変更前後の例から Coccinelle の意味パッチを推論する。次の費用比較では従来方式にも例からの規則生成を許し、Mizume 固有の利得は未見の例外判定・要求の対応づけ・後続の修正で残る費用から検証する。 |
| Yang ほか [SWE-agent](https://arxiv.org/abs/2405.15793) と Kim ほか [CODESTRUCT](https://arxiv.org/abs/2604.05407) | エージェント向けの編集単位、検証前後の失敗、トークンコストを比較する動機になる。後者の報告は既存ソースの AST を使う実験であり、SPG の効果は独立に測定する。 |
| [Salsa](https://github.com/salsa-rs/salsa/blob/master/book/src/overview.md) | 入力変更と派生計算を分ける。依存が動的に増える場合の再計算基盤の候補。 |
| [Halide のスケジューリング](https://halide-lang.org/papers/autoscheduler2019.html) と [MLIR Transform dialect](https://mlir.llvm.org/docs/Dialects/Transform/#transformalternatives-transformalternativesop) | 計算と実行方法を分け、許容する方法を探索できる。実装生成の比較では既存の自動スケジューラや条件付き変換も使う。 |
| Willsey ほか [egg](https://arxiv.org/abs/2004.03082) | 正当な書き換えで得た同値候補をまとめ、費用モデルで実装を選ぶ。同じ方法を使う対照を用意し、保持する製品条件と対象負荷を変更した後に必要な作業を比較する。 |
| [LLVM Language Reference](https://llvm.org/docs/LangRef.html) と [Cranelift IR](https://github.com/bytecodealliance/wasmtime/blob/main/cranelift/docs/ir.md)、[Object backend](https://github.com/bytecodealliance/wasmtime/blob/main/cranelift/docs/index.md) | 型付き SSA とネイティブ生成を再利用できる。双方向の編集プロトコルと要求追跡は SPG 側に置く。 |
| [Cyclone の領域と資源管理](https://homes.cs.washington.edu/~djg/papers/CS-TR-4514.pdf)、[Oxide](https://www.ccs.neu.edu/home/amal/submitted/oxide.pdf)、[Go の GC ガイド](https://go.dev/doc/gc-guide) | 領域、別名制御、GC の違いを比較する。MVP における選択と将来の評価軸は [具体設計](DESIGN.md#メモリと効果) に記す。 |

包含木を持つ方式には順序、スコープ、一意な所有元を扱いやすい利点がある。構文モデルと意味モデルを別々の正本にすると変更の同期が必要になる。全ての辺を同等に扱うグラフでは共有と差し替えの自由度が高い一方、文の順序や再帰を許す辺の区別を別途定義することになる。Mizume の初期 SPG は、構文解析を前提にしない単一の意味モデルに、型で区別した包含辺と参照辺を持たせる。

バックエンドは macOS の arm64・x86_64 で利用できる LLVM と [Clang ドライバ](https://clang.llvm.org/docs/CommandGuide/clang.html) を使う。LLVM の C API や Rust バインディングには導入・ABI 互換性のコストがあり、Cranelift のオブジェクト生成には別の依存とリンク工程が必要になる。LLVM IR の直列化を採用すると依存が少なく、最適化とリンクをその環境で検証できる。IR の文字列は一時的な派生物で、ユーザーやエージェントが編集するソースを必要としない。複数ターゲットやコンパイル時間が課題になれば、同じ SPG 入力で Cranelift を比較する。

成果物を一度構築し、そのハッシュを承認に結び付けて配布する仕組みは既存の CI でも使える。SLSA の検証要約は、成果物のハッシュとの対応と署名の検証を求める。Mizume の比較では同じバイナリを再利用できる対照を認め、候補の構築、変更した製品条件に基づく再検証、承認を取り直す作業を測る。 [SLSA の検証要約](https://slsa.dev/spec/v1.2/verification_summary)・[再現可能ビルドの定義](https://reproducible-builds.org/docs/definition/)

## 計算の意味から入出力の実装を選ぶ

Halide は画像処理の計算と実行順序・配置を明示的に分ける。Stream Fusion は消費される中間ストリームを変換し、データ構造の割り当てを省く。Mizume では、処理中に保持できる入力容量を製品の条件とし、順序付きの畳み込みに必要な状態だけを次の区間へ渡す方法を試す。分割の自由は、純粋で有限な一バイト更新を同じ順序で適用することから得られる。外部作用や失敗の順序を変え得る実装には追加の根拠が要る。 [Halide の原論文](https://people.csail.mit.edu/jrk/halide-pldi13.pdf)・[Stream Fusion の原論文](https://www.cs.tufts.edu/~nr/cs257/archive/duncan-coutts/stream-fusion.pdf)・[Mizume での校正](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FILE_FOLD_SCHEDULE.md)

Farzan と Nicolet は、順次ループから並列実行に必要な結合関数や補助状態を合成する方法を示した。Mizume の校正では、一バイト更新の意味から、加算またはビット線形の区間要約を導く。証明を小さくするため、候補の一バイト更新の同値性と、その候補から結合規則が従うことを分けて検証する。 [Farzan・Nicolet の原論文](https://www.cs.utoronto.ca/~azadeh/resources/papers/pldi17.pdf)・[区間結合の試作](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FILE_FOLD_SCHEDULE.md#更新式だけから区間の結合を導く)

## 根から開いたファイルの範囲を照合する

Research Bで、根の相対名から開く入力を既存の `with_file_input` に加えた。全量読取りの上限を広げる案は、入力全長に比例してバッファを使う。範囲ごとに相対名を開く案では、各読取りで同じ実体を使う保証が要る。採用した方式は、記述子と予算をスコープに結び付け、直接パスと根付き相対名から同じ `byte_buffer.range` を使う。

公開v0.13.0のmacOS添付94件・14,028,586バイトと、GNU/Linux添付98件・15,520,435バイトを照合した。独立したtar読取りと一覧・報告がバイト単位で一致した。末尾1バイトの変更で既存の名前付き報告を保持し、終端確認込みの32 MiBちょうどを受理して1バイト超過を拒否した。Linux添付のコンパイラは一度開き、206回の範囲読取りと1回のEOF確認を行った。 [公開添付](https://github.com/rvo-jp/Mizume/releases/tag/v0.13.0)・[利用条件](../apps/tree-content-audit/README.md#大きなファイルを含む配布物の照合)

論理長4,546,108,579バイトの公開DINOv2アーカイブは、固定ETagで取得した三範囲40,331バイトだけを疎ファイルに置いた。両arm64環境で位置4,546,068,352の `version` の2バイトが独立したZIP読取りと一致した。Linuxでは同じ記述子から2バイトを読み、承認した末尾で1バイトの読取りを要求してEOFを確認した。 [入力範囲と承認値](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/positioned-file-input/zip64-member.json)

対照には既存のRust版を使い、大きな葉は同じ相対解決・位置読取り・64 KiBの窓・終端確認で照合した。各環境で同じ一覧・報告を使い、実行順を交替して21対を測った。時間はCLI起動から標準出力の完了まで。小容量では大きい葉を一覧から除き、同じ小容量入力で比較した。

| 環境と対象 | Mizumeの中央値 | Rustの中央値 | 対ごとの比の中央値 |
| --- | ---: | ---: | ---: |
| macOS arm64、全94件 | 13.04 ms | 12.10 ms | 1.08 |
| Debian 12 arm64のVM、全98件 | 12.01 ms | 10.31 ms | 1.17 |
| macOS arm64、128 KiB以下の92件 | 4.52 ms | 4.72 ms | 0.99 |
| Debian 12 arm64のVM、128 KiB以下の89件 | 0.84 ms | 0.81 ms | 1.02 |

追加の41対では、同じ配布物・64 KiBの窓・照合結果で、位置読取りとハッシュ更新の計測点を分けた。数値は各区間の中央値。コードはApple Clang 21およびDebianのClang 16で生成した。 [Rust対照の基準版](https://github.com/rvo-jp/Mizume/tree/4a717ea55cb8ea373cdd851b989bcdc00e8a8eb7/benchmarks/files/rooted_release/control)

| 環境 | 位置読取り Mizume / Rust | ハッシュ更新 Mizume / Rust |
| --- | ---: | ---: |
| macOS arm64 | 0.93 / 0.86 ms | 6.80 / 5.81 ms |
| Debian 12 arm64のVM | 1.69 / 1.61 ms | 8.41 / 6.74 ms |

作業バッファを一つ再利用する試作は、両環境で実行時間の差が1%以内だった。範囲の確認と既存実装の呼出しをまとめる試作では、Linuxで約1%短縮した。既存のRustCrypto `sha2` 0.11.3に大きいファイルの更新を委ねる試作は、Linuxで中央値10.93 msから9.22 msまで縮まり、同じライブラリを使うRust対照は9.15 msだった。macOSでは大容量の差は約1%短縮で、小容量は約18%遅くなった。試作のmacOS実行ファイルは約54 KiBから約1.4 MiBに増えた。今回の処理量では既存の実装を採用する。測ったのは実行時の費用。 [RustCryptoのSHA-2実装](https://docs.rs/sha2/0.11.3/sha2/)

### 入力の論理長と処理中に必要な資源を分ける

Mizumeの添付より大きい実データとして、uv 0.13.17の公式arm64添付を選んだ。添付の承認値を確かめ、内容は実行せずに照合した。

| 配布物 | 最大の葉 | 内容の合計 |
| --- | ---: | ---: |
| macOS arm64 | 29,313,568バイト | 29,648,096バイト |
| Linux arm64 | 33,804,368バイト | 34,102,072バイト |

両方とも16 MiBの葉上限を超え、Linux添付は32 MiBの累計上限も超えた。構造操作で暫定の上限を与えた試作は、既存の64 KiBの窓で両方を照合した。macOSで計測した最大常駐メモリは約1.7 MBだった。上限拡張に合わせ、不正な長さはEOF確認を含む予算に収まらない値にする。既定と `large` の上限を保ち、明示した `archive` で根の予算を64 MiBにする。読取り予算はディレクトリスコープ・入口のパス・実行全体で共有する。 [uvの固定リリース](https://github.com/astral-sh/uv/releases/tag/0.13.17)・[現在のプロファイル](../apps/tree-content-audit/README.md#大きなファイルを含む配布物の照合)

## 複数の結果を同じ処理の成果として確定する

既存の研究では、前段が全バイトを出した後に異常終了すると、後段が単独で保存した出力は置き換わることを確かめた。今回、同じ要件に属する二つの成果を個別に確定した場合を調べた。2025年5月21日のMBTA原本2,760,648行から、路線の集計JSONと、停留所名付きのCSVを作った。別のCSV読取りと比較し、Red 69,426行、Blue 31,536行の内容が一致した。Blueに更新する途中で停留所の照合を失敗させると、個別に確定した宛先にはBlueの集計とRedのCSVが残った。PCMから生成したWAVEと検査JSONの二つでも、組み合わせが崩れることを確かめた。 [先行する単一出力の実験](https://github.com/rvo-jp/Mizume/blob/959e904d0978192091317619240f1ca32fc0f982/docs/studies/OWNED_ROW_INDEX.md#コピーした停留所名を次の処理で借りる)・[MBTAの固定入力](https://cdn.mbtace.com/archive/20250521.zip)

両結果を新しいディレクトリに作り、全工程が成功してから読取り先を指す一つの名前を置き換える対照では、失敗時に旧版の両結果が残った。確定前に読取り先を取得した利用側は旧版の両方を読み、確定後に取得した利用側は新版の両方を読んだ。この対照には、利用側が処理開始時に一度だけ版を選ぶ契約がある。SQLite 3.50.1でも同じ二組のバイト列を一つのトランザクションに入れ、途中のロールバックと新旧の読取りを再現した。ファイル用の対照は外側の実行手順で構成した。現在のMizumeでは、単一の出力を指定する構造編集が通り、保護外の宛先と、同じ入口に二つの確定要求を置く編集が構造検査で拒否された。 [現在の出力確定](PROTOCOL.md#成功時に出力ファイルを置換する)

次の仮説は、成果のグループとデータ依存を意味論に持たせれば、Kernelが確定の前提となる処理を依存から導けること。試作では、GTFSとWAVEの依存を別々に宣言し、検査を途中へ追加した後の成功・失敗192通りを列挙した。新しい検査の失敗はグループの確定を止め、出力に寄与しない計測処理の失敗は確定を妨げなかった。さらに、集計だけの要求とCSVを含む要求をモデル上で切り替えた。64通りのうち、全分岐の成功を求める規則は集計だけの成功を7通り拒否し、任意の分岐の成功を認める規則はCSVを指定した失敗を7通り受理した。確定条件は、実際に選ばれた成果の依存を追う必要がある。

GTFSとWAVEの同じネイティブ処理を、依存から必要な工程を組み立てる一つの外側の実行器でも試した。GTFSの中間CSVに集計件数の照合を、WAVEに独立したデコーダーによるフレーム数の照合を付けた。どちらも確定する成果の宣言を変えずに検査が入り、追加された検査が失敗した試行では旧版が残り、成功した試行では新版を取得できた。単一出力の構造検査、成果のグループの対照、依存から検査を選ぶ試作は、macOSとGNU/Linuxのarm64で結果が一致した。

必須の検査が結果を返さないケースもmacOSの試作で加えた。処理が正常に戻った場合でも、明示的な合格が得られなければ旧版を維持した。Dagsterは成果に付けた検査で後続処理を止められる。Icebergは読取り側が版を選び、更新側がメタデータへの参照を一度に切り替える。比較では、既存ツール側でも結果の欠落を判定し、同等の確定条件を構成する。 [Dagsterの検査規則](https://dagster.io/docs/api/dagster/asset-checks)・[Icebergのスナップショット](https://iceberg.apache.org/spec/#optimistic-concurrency)

実行手順と確定条件をSPGの個々の処理に記録する案と、成果・資源・依存を記録して実行手順をKernelが導く案を、同じ初回構築と要求変更で比較する。Rustの実行計画やSQLiteで同じ条件を共有できる対照を使い、発行方式そのものの再実装費用と、エージェントから実際に消える判断・編集を観測する。 [SQLiteの読取り分離](https://sqlite.org/isolation.html)

## 利用契約を照会と検証に共用する

Koka は高階関数も含めて型と作用を推論する。Dafny は事前・事後条件と、読み書きの許されるメモリの範囲を宣言して検証する。LLVM IR の `memory` 属性は、引数が指す領域などについて呼び出しが行い得るメモリアクセスを表す。作用の推論、宣言契約、最適化向けの情報はそれぞれ適用先が異なる。 [Koka の論文](https://arxiv.org/abs/1406.2061)・[Dafny のフレーム仕様](https://dafny.org/dafny/DafnyRef/DafnyRef.html#sec-framing)・[LLVM の関数属性](https://llvm.org/docs/LangRef.html#function-attributes)

Mizume では、まず同じファイル作用の解析を、公開関数の選択と保持契約の検査に使う。仮引数の名前や名前から推定した役割は判定条件に含めず、作用が到達し得る引数を検査する。解析では確定したリビジョンの作用、保持要求では後続編集が従う制約を扱う。対象を特定できない作用には保留を返す。候補を利用する適合性には、型と作用に加え、戻り値・失敗・資源など、依頼に必要な契約が要る。 [作用による選択と独立の採点](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/API_PRESENTATION.md#型とファイル作用をもとに公開入口を絞る)

新しい効果分類は、エージェントが実装を読むか、判断をやり直す実際の場面で優先する。割り当てのようにバックエンドの選択に依存する性質は生成系の根拠と結び付ける。外部処理の性質を主張する場合は、宣言の出所と対象ビルドを固定し、Kernel 内で検証した条件と区別できることを求める。扱える効果の種類を増やす場合や表示形式を変える場合は、条件が同じ対照で選択の正確さと総費用を計測する。

## 統合時に構造変更を再適用する

RefMerge は Java のリファクタリングを履歴から同定し、Git の統合後に再適用する。リファクタリングが競合に関与する2,001件のうち497件で競合を解消または縮小し、214件では競合行が増えた。この母数は競合のある選定済みのシナリオで、一般の統合での成功率を表さない。Mizume は、承認済みの移行範囲と検査できる委譲を入力にし、統合後も同じ根拠を確認できる呼び出しを変換する。ソース側にも意味で参照を解決する言語サーバーや Clang の AST 変換、一括適用と統合ゲートを認め、既存の自動化で解ける統合を除いた費用も測る。 [RefMerge の実証](https://arxiv.org/abs/2112.10370)・[rust-analyzer の構造検索](https://rust-analyzer.github.io/book/features.html#structural-search-and-replace)・[Clang Transformer](https://clang.llvm.org/docs/ClangTransformerTutorial.html)

## 変更例から候補空間を得るための対照

Chromium の規則更新では、研究側が編集可能な定義と規則ファイルの対応を指定した。次の仮説は、変更された値がどの要求に由来するかを Kernel が追跡し、同じ判断に参加する処理全体で、古い値の読み直しと正当な別用途とを区別すること。候補空間を案件ごとに人が与える費用と、従来のコンパイラで同じ追跡を行う費用を含める。

例から変換を推論する既存対照に SPINFER がある。論文の難例 40 群では、一部ファイルから推論して残りのファイルに適用した精度が平均 86%、再現率が平均 49%。2018 年の抽出例 40 群では同じ評価が平均 87%、62%。評価単位は制御フローグラフの変更で、実行時の正しさや LLM 入力ではない。論文の CPU 周波数 API の例では学習例にない引数の種類と、例中に共通する余分な制約が適用漏れにつながった。Mizume の対照にも変更例、旧実装の定義、同等の解析と一括編集を許す。 [SPINFER の評価方法と失敗例（4 節）](https://www.usenix.org/system/files/atc20-serrano.pdf)

Linux の CPU 周波数設定では、修正前の呼び出しと上下限の読み取りから、上流が変更した 7 関数を C の構文解析で特定した。同じ値をローカル変数経由で渡すと予測が崩れ、通常の Clang ではその差が最適化で消えた。クロック要求の転送では、親子両方の制約を満たす判断を従来の C でも共通化できた。後続修正には、フィールドの規則を検証しても発見できないプロバイダー間の接続条件がある。 [変更範囲・反証・費用条件](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/VALUE_PROVENANCE.md)

## 変更後に再実行する試験を選ぶ

Rothermel と Harrold の手法は、旧版と新版の制御フローを照合し、旧版の試験記録と合わせて、変更が結果に影響し得る試験を選ぶ。安全性の議論は、入力や実行条件を揃えて変更の効果を調べる場合に成立する。Mizume で使う場合も、試験の入力、出力条件、実行環境、コード生成の条件を同じ証拠に結び付ける必要がある。 [Rothermel and Harrold, 1997](https://doi.org/10.1145/248233.248262)

旧版で空だった分岐に代入を挿入すると、新しく追加したノード ID の実行記録は旧版に存在しない。この構造変更を試したところ、保持例の結果が 0 から 42 に変わり、現行の静的レビューはその例を影響範囲に含めた。絞り込む際は、旧版で実行したノード ID に加えて、挿入した処理に至る制御フローの変化を検査する。まず閉じた関数例で、選択した例と全例の判定を照合する。構造レビューで得られる候補範囲と、実際に差が出た入力は分けて計測する。 [XXH32 の観測](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CHANGE_REVIEW.md#xxh32-の共有実装を変更した場合)
