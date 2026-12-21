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
| [Cyclone の領域と資源管理](https://homes.cs.washington.edu/~djg/papers/CS-TR-4514.pdf)、[Oxide](https://www.ccs.neu.edu/home/amal/submitted/oxide.pdf)、[Go の GC ガイド](https://go.dev/doc/gc-guide) | 領域、別名制御、GC の違いを比較する。MVP における選択と将来の評価軸は [具体設計](../reference/DESIGN.md#メモリと効果) に記す。 |

包含木を持つ方式には順序、スコープ、一意な所有元を扱いやすい利点がある。構文モデルと意味モデルを別々の正本にすると変更の同期が必要になる。全ての辺を同等に扱うグラフでは共有と差し替えの自由度が高い一方、文の順序や再帰を許す辺の区別を別途定義することになる。Mizume の初期 SPG は、構文解析を前提にしない単一の意味モデルに、型で区別した包含辺と参照辺を持たせる。

バックエンドは macOS の arm64・x86_64 で利用できる LLVM と [Clang ドライバ](https://clang.llvm.org/docs/CommandGuide/clang.html) を使う。LLVM の C API や Rust バインディングには導入・ABI 互換性のコストがあり、Cranelift のオブジェクト生成には別の依存とリンク工程が必要になる。LLVM IR の直列化を採用すると依存が少なく、最適化とリンクをその環境で検証できる。IR の文字列は一時的な派生物で、ユーザーやエージェントが編集するソースを必要としない。複数ターゲットやコンパイル時間が課題になれば、同じ SPG 入力で Cranelift を比較する。

成果物を一度構築し、そのハッシュを承認に結び付けて配布する仕組みは既存の CI でも使える。SLSA の検証要約は、成果物のハッシュとの対応と署名の検証を求める。Mizume の比較では同じバイナリを再利用できる対照を認め、候補の構築、変更した製品条件に基づく再検証、承認を取り直す作業を測る。 [SLSA の検証要約](https://slsa.dev/spec/v1.2/verification_summary)・[再現可能ビルドの定義](https://reproducible-builds.org/docs/definition/)

## 計算の意味から入出力の実装を選ぶ

Halide は画像処理の計算と実行順序・配置を明示的に分ける。Stream Fusion は消費される中間ストリームを変換し、データ構造の割り当てを省く。Mizume では、処理中に保持できる入力容量を製品の条件とし、順序付きの畳み込みに必要な状態だけを次の区間へ渡す方法を試す。分割の自由は、純粋で有限な一バイト更新を同じ順序で適用することから得られる。外部作用や失敗の順序を変え得る実装には追加の根拠が要る。 [Halide の原論文](https://people.csail.mit.edu/jrk/halide-pldi13.pdf)・[Stream Fusion の原論文](https://www.cs.tufts.edu/~nr/cs257/archive/duncan-coutts/stream-fusion.pdf)・[Mizume での校正](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FILE_FOLD_SCHEDULE.md)

Farzan と Nicolet は、順次ループから並列実行に必要な結合関数や補助状態を合成する方法を示した。Mizume の校正では、一バイト更新の意味から、加算またはビット線形の区間要約を導く。証明を小さくするため、候補の一バイト更新の同値性と、その候補から結合規則が従うことを分けて検証する。 [Farzan・Nicolet の原論文](https://www.cs.utoronto.ca/~azadeh/resources/papers/pldi17.pdf)・[区間結合の試作](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FILE_FOLD_SCHEDULE.md#更新式だけから区間の結合を導く)

## 根から開いたファイルの範囲を照合する

Research Bで、根の相対名から開く入力を既存の `with_file_input` に加えた。全量読取りの上限を広げる案は、入力全長に比例してバッファを使う。範囲ごとに相対名を開く案では、各読取りで同じ実体を使う保証が要る。採用した方式は、記述子と予算をスコープに結び付け、直接パスと根付き相対名から同じ `byte_buffer.range` を使う。

公開v0.13.0のmacOS添付94件・14,028,586バイトと、GNU/Linux添付98件・15,520,435バイトを照合した。独立したtar読取りと一覧・報告がバイト単位で一致した。末尾1バイトの変更で既存の名前付き報告を保持し、終端確認込みの32 MiBちょうどを受理して1バイト超過を拒否した。Linux添付のコンパイラは一度開き、206回の範囲読取りと1回のEOF確認を行った。 [公開添付](https://github.com/rvo-jp/Mizume/releases/tag/v0.13.0)・[利用条件](../../apps/tree-content-audit/README.md#大きなファイルを含む配布物の照合)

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

両方とも16 MiBの葉上限を超え、Linux添付は32 MiBの累計上限も超えた。構造操作で暫定の上限を与えた試作は、既存の64 KiBの窓で両方を照合した。macOSで計測した最大常駐メモリは約1.7 MBだった。上限拡張に合わせ、不正な長さはEOF確認を含む予算に収まらない値にする。既定と `large` の上限を保ち、明示した `archive` で根の予算を64 MiBにする。読取り予算はディレクトリスコープ・入口のパス・実行全体で共有する。 [uvの固定リリース](https://github.com/astral-sh/uv/releases/tag/0.13.17)・[現在のプロファイル](../../apps/tree-content-audit/README.md#大きなファイルを含む配布物の照合)

## 複数の結果を同じ処理の成果として確定する

既存の研究では、前段が全バイトを出した後に異常終了すると、後段が単独で保存した出力は置き換わることを確かめた。今回、同じ要件に属する二つの成果を個別に確定した場合を調べた。2025年5月21日のMBTA原本2,760,648行から、路線の集計JSONと、停留所名付きのCSVを作った。別のCSV読取りと比較し、Red 69,426行、Blue 31,536行の内容が一致した。Blueに更新する途中で停留所の照合を失敗させると、個別に確定した宛先にはBlueの集計とRedのCSVが残った。PCMから生成したWAVEと検査JSONの二つでも、組み合わせが崩れることを確かめた。 [先行する単一出力の実験](https://github.com/rvo-jp/Mizume/blob/959e904d0978192091317619240f1ca32fc0f982/docs/studies/OWNED_ROW_INDEX.md#コピーした停留所名を次の処理で借りる)・[MBTAの固定入力](https://cdn.mbtace.com/archive/20250521.zip)

両結果を新しいディレクトリに作り、全工程が成功してから読取り先を指す一つの名前を置き換える対照では、失敗時に旧版の両結果が残った。確定前に読取り先を取得した利用側は旧版の両方を読み、確定後に取得した利用側は新版の両方を読んだ。この対照には、利用側が処理開始時に一度だけ版を選ぶ契約がある。SQLite 3.50.1でも同じ二組のバイト列を一つのトランザクションに入れ、途中のロールバックと新旧の読取りを再現した。ファイル用の対照は外側の実行手順で構成した。現在のMizumeでは、単一の出力を指定する構造編集が通り、保護外の宛先と、同じ入口に二つの確定要求を置く編集が構造検査で拒否された。 [現在の出力確定](../reference/FILE_IO.md#成功時に出力ファイルを置換する)

次の仮説は、成果のグループとデータ依存を意味論に持たせれば、Kernelが確定の前提となる処理を依存から導けること。試作では、GTFSとWAVEの依存を別々に宣言し、検査を途中へ追加した後の成功・失敗192通りを列挙した。新しい検査の失敗はグループの確定を止め、出力に寄与しない計測処理の失敗は確定を妨げなかった。さらに、集計だけの要求とCSVを含む要求をモデル上で切り替えた。64通りのうち、全分岐の成功を求める規則は集計だけの成功を7通り拒否し、任意の分岐の成功を認める規則はCSVを指定した失敗を7通り受理した。確定条件は、実際に選ばれた成果の依存を追う必要がある。

GTFSとWAVEの同じネイティブ処理を、依存から必要な工程を組み立てる一つの外側の実行器でも試した。GTFSの中間CSVに集計件数の照合を、WAVEに独立したデコーダーによるフレーム数の照合を付けた。どちらも確定する成果の宣言を変えずに検査が入り、追加された検査が失敗した試行では旧版が残り、成功した試行では新版を取得できた。単一出力の構造検査、成果のグループの対照、依存から検査を選ぶ試作は、macOSとGNU/Linuxのarm64で結果が一致した。

必須の検査が結果を返さないケースもmacOSの試作で加えた。処理が正常に戻った場合でも、明示的な合格が得られなければ旧版を維持した。Dagsterは成果に付けた検査で後続処理を止められる。Icebergは読取り側が版を選び、更新側がメタデータへの参照を一度に切り替える。比較では、既存ツール側でも結果の欠落を判定し、同等の確定条件を構成する。 [Dagsterの検査規則](https://dagster.io/docs/api/dagster/asset-checks)・[Icebergのスナップショット](https://iceberg.apache.org/spec/#optimistic-concurrency)

実行手順と確定条件をSPGの個々の処理に記録する案と、成果・資源・依存を記録して実行手順をKernelが導く案を、同じ初回構築と要求変更で比較する。Rustの実行計画やSQLiteで同じ条件を共有できる対照を使い、発行方式そのものの再実装費用と、エージェントから実際に消える判断・編集を観測する。 [SQLiteの読取り分離](https://sqlite.org/isolation.html)

### 依存を共有する既存ツールを対照にする

同じ GTFS・WAVE の CLI を、出力の依存から検査を選ぶ Rust 試作と、GNU Make 3.81 と SQLite 3.50.1 の対照で組み合わせた。Make ではファイルの生成と合格の前提を別のターゲットにし、成果に結び付く検査を後から前提に追加した。SQLite では一つのトランザクションで成果の組と世代を更新した。両方式で途中検査の失敗、明示的な合格結果の欠落、更新の出発点が別の書き手により進んだ場合を拒否し、既存の読取り側は旧版の組を読み続けた。GTFS は選んだ路線の表と件数、WAVE は PCM 全体とフレーム数を独立に照合した。対照と試作の公開ファイルはバイト単位で一致した。 [Make の前提条件](https://www.gnu.org/software/make/manual/html_node/Prerequisite-Types.html)・[SQLite のトランザクションと読取り](https://www.sqlite.org/isolation.html)

検査追加の作業を減らすには、成果との関係を同じ宣言から辿れればよい。この校正では、各工程が利用するファイルを試作にも Make にも明示した。Mizume の検証では、処理の意味構造と利用側との結び付きが変わったときに、実行計画・保持例・検証範囲を別々に直す仕事が残るかを次に調べる。現在の試作は、二つの名前へのファイル置換を一括で保証するものではなく、一度選んだ世代から両方を読む利用契約を使った。処理に失敗したときに旧版を保持することを調べた。書込み中にプロセスが強制終了したときの復旧や、電源断後の永続性はこの比較の対象外とした。

### 入力版を工程間で共有する

固定した MBTA データの停車時刻を一件だけ変えた次版を用意し、集計の終了と表の抽出の間に入力先の選択を切り替えた。工程ごとに現行の入力先を解決すると、集計件数の照合自体は合格したが、表に次版の時刻が入った。開始時に不変な入力版を一度だけ選ぶ方式では、件数と表が旧版の独立した期待結果と一致した。出力の一括確定に加え、入力グループも一つの版として扱う必要がある。対象の入力は選択後に変更されない版を使用した。

両製品で次に比較する候補は、ファイルのパスから独立した成果の役割を定め、参照や作用から選択した成果へ伝わる検査を求める方式。たとえば GTFS の抽出済みの停車行の役割に照合を付け、別の出力形式でも同じ役割を受け取る経路はその条件を引き継ぐ。全体を実行してから合格を決める方法、入口の戻り値で選んだ成果だけを確定する方法、利用側が公開ビューを選び必要な計算を求める方法を比較する。選択しなかった成果の条件まで課すと、正しい集計単独の要求を拒否する。外部コマンドと起源が確定できない作用は、観測または判断を要する箇所として扱う。

### 確定前に検査条件の版を照合する

GTFS と WAVE で、検査を実行している途中に、成果の参照先を保ったまま必須の検査条件を追加した。GTFS では選択行に最低件数を求め、WAVE では採用するサンプルレートを変更した。成果の元の版だけを照合する試作は、新たな条件を満たさない候補を両方で確定した。出発点と有効な条件の版を一つのロック内で照合すると、旧条件での候補を拒否して旧成果を維持した。有効な条件で改めて実行すると、追加検査で候補を拒否した。Make と SQLite の対照も、成果の世代と条件の世代を同じトランザクションで照合すると旧成果を維持した。

条件は製品の成果を作る処理や公開先と別々に改訂される。検査した時点の条件と候補を確定時まで対応付ける必要がある。条件全体の版が変わったときに毎回すべてを再検査すると、別の成果だけの条件変更でも不要な再実行が起きる。候補を現行の条件から再計画し、実行済みの検査を引き継げる範囲は、対象と検査の参照先がどこまで特定できるかで判定する。

### 後続の処理に渡す条件と成果を確定する条件

GTFS の抽出 CSV を停留所名の結合に、WAVE をレイアウト読取りに渡すとき、後続処理が確認済みの入力を要求する場合を試した。抽出 CSV は集計件数、WAVE は元の PCM と独立に照合する。各検査が合格を返さなかった場合、成果の確定時にだけ検査する順序では後続処理まで起動した。後続処理の前提に検査を置くと、両製品でその起動を防いだ。どちらも以前の成果を維持した。

一方、結合済みの CSV やレイアウト JSON と照合する検査は、後続出力の生成後に実行できる。その検査も元データを読む条件にすると、後続処理と検査の依存が循環する。試作と Make・SQLite の対照で、循環と必要な前提検査の欠落を処理開始前に拒否した。正常時の二成果は両方式でバイト単位に一致した。プログラム表現では、後続処理が検査済み入力を必要とすることと、選択した成果を確定する条件を個別に表せるようにする。

### GTFS の集計と表を一回の走査で作る

`gtfs-route-count` の同じ走査から件数 JSON と名前付きの抽出 CSV を作る SPG を試作した。Red と Blue で、既存の二つのモードを個別に実行した結果と CSV のバイト列および集計が一致した。対照は従来の Rust の行読取り・検査に一時 CSV への書込みを加え、同じ走査で両結果を作った。両方の一回走査版で、終盤の不正行と標準出力への書込み失敗に対して既存の CSV を維持することを照合した。 [Rust の対照の基準版](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/files/projection_rust/src/bin/gtfs-route-count-rust.rs)

macOS arm64 の CLI 起動から両出力までを各12回測った。各回で実行順を交替し、出力は全試行で比較した。時間は中央値。

| 路線 | Mizume の二回走査 | Mizume の一回走査 | Rust の一回走査 |
| --- | ---: | ---: | ---: |
| Blue | 1,266.73 ms | 635.32 ms | 557.03 ms |
| Red | 1,278.23 ms | 642.25 ms | 568.96 ms |

この計測では同じ走査を重ねた費用を削減できた。一回走査の Mizume は Rust より約13〜14%遅かった。今後比較するのは、成果と検査の独立した宣言を維持しながら、同じ入力を処理する計算を Kernel が共有できる範囲。独立に生成物を検査する関数は、生成側が保持している予定値から結果を推定すると検査の意味が変わる。WAVE の実ファイルをデコーダーで照合する条件はその例。

### CLI の位置引数を仮引数 ID に結び付ける

GTFS の名前付けと WAVE 生成で、型が同じ二つのパス仮引数の内部順を入れ替えた。従来の暗黙の位置付けでは型検査を通っても外部引数を誤った用途に解釈し、保存例の検証が失敗した。意図して公開順を改訂する対照では、呼び出し元と保存例の引数を移し、WAVE ではヘルプの期待出力も更新すると合格した。

公開順を `command_line.positionals` に仮引数 ID で保存すると、同じ内部変更を関数ノード一件で確定できた。GTFS の11件と WAVE の33件の保存例、既存のヘルプと起動引数が通り、固定した実入力から生成した集計と表、WAVE と検査 JSON は比較した版とバイト単位で一致した。公開順だけを従来の順と同じ値で明示し、内部を変えない場合は、この環境で実行ファイルも一致した。 [位置引数の意味論](../reference/FILE_IO.md#ヘルプと名前付きオプションを持つ実行入口)

公開する CLI の順を意図して改訂した別試行では、旧版の位置引数をそのまま渡した二つの工程が失敗した。同じ仮引数 ID に登録した配線を `overview` の入口契約で並べ直し、照会した版を指定して実行ファイルを生成すると、利用側の配線を直さずに発行できた。この試行では GTFS の名前付けに3個、WAVE 生成に6個の仮引数を結び付けており、両製品で公開された組は旧版と同じバイト列になった。公開順に関する保持例の改訂は別途行った。 [入口契約と版の照合](../reference/AGENT_TOOLS.md#実行入口の公開引数と作用を取得する)

確定時レビューも同じ引数順を使い、読取り上限と成功時の出力確定を旧版の公開位置で比較する。公開 CLI だけの変更も影響範囲に入るので、対応する旧例が再実行される。Rust・C++ も公開 CLI の解析と内部関数を分けられる。従来方式との費用比較では、公開引数を共通宣言から生成し、呼び出し側も識別子で結び付ける対照を認める。

### 製品の振る舞いを検査する引数を仮引数に結び付ける

GTFS の二つの入力パスと、WAVE のチャンネル数・サンプルレートの公開順をそれぞれ変更した。保存例をすべて `argv` として持つ対照は GTFS で11件、WAVE で33件を改訂した。仮引数に結び付けた試行は事前に GTFS で10件、WAVE で28件を移行し、公開順の変更時はそれぞれ1件と5件を改訂した。両方式で保存したネイティブ例をすべて通過し、同一製品で生成した実行ファイルも同一だった。WAVE の順変更では読取り上限と保存先の公開位置を保った。生の呼び出しを残した基準例は旧版レビューでそれぞれ1件と4件の回帰を示した。

移行では、ヘルプ、オプションを省略したときの挙動、受理しない綴り、公開順を固定する利用例を選んで `argv` に残した。最初の移行は事前の判断と編集を必要とする。後の改訂で同じ仮引数を使う検査には編集が要らない。Rust側で名前付きのフィクスチャと CLI の共通宣言を使う場合も同じ削減を期待できる。比較では、ケースの意図と公開互換性の根拠をどこから取得するかを含めて作業を測る。 [仮引数に結び付けた実行条件](../reference/FILE_IO.md#ヘルプと名前付きオプションを持つ実行入口)

### 選択したモードで引数の作用を判断する

`gtfs-stop-times` の二番目の位置引数は、`compare` では入力、`project` では出力になる。全モードの作用を集めると同じ仮引数に読取りと書込みが返る。入口の直接分岐から呼び先を特定し、既存の作用解析を公開仮引数に投影すると、`compare` は二つの読取り、`project` は一つの読取りと一つの書込みになった。仮引数への配線を決める試作は、この照会で引数の役割を照合した。

同じ MBTA 原本から1024行と1025行の入力を用意し、時刻を一件改訂した。比較 JSON は一致1023、変更1、右側のみ1。変換 TSV は `-` で受け取った標準出力と名前付き出力が一致した。二成果を選んだときに比較の検査を失敗させると旧版を保持し、変換だけを選んだ要求は確定した。Make 側でも同じ依存を登録すると結果が一致した。WAVE の `pcm`、`rear`、`side` は入口形が異なるため、全モードの作用を使用した。可能な作用の照会に加え、実行時に成果と検査結果を照合する。 [モードの作用の照会](../reference/AGENT_TOOLS.md#実行入口の公開引数と作用を取得する)

二つの工程で構成した GTFS と WAVE の試作は、引数 ID と選択肢の値から、その版で有効な名前・ラベル・位置を再取得した。GTFS は集計と抽出の一回走査版を使い、モード名と停留所名を結合する入口の公開順を変更した。WAVE では `pcm` のラベル、オプション名と位置を変更した。公開側の使用法と旧例を改訂し、成果を組み立てる配線は同じまま両方を再構築した。入口の照会と生成した実行ファイルの版を照合し、公開した成果は従来の組と同じバイト列だった。読取りと出力を誤って入れ替えた組み合わせは、両方とも生成前に拒否した。ここで使った参照は同じ SPG の改訂を対象とする。取り込みで番号が変わる場合は参照の対応も必要になる。

### 組み立て先の割当が変わる場合

GTFS と WAVE のコンポーネントを、新しいグラフと、別の宣言および固定依存をすでに持つグラフに組み立てた。両方の入口で仮引数の番号が変わり、WAVE の選択肢もコンポーネントのローカル ID から解決した。`assemble_component` が返す対応で同じ配線を組み立て、GTFS の CSV 4,287,843バイトと WAVE 720,044バイトがそれぞれ一致した。組み立てに使った対応表から必要な ID だけを返すことで、従来の数値 ID がどこへ割り当てられたかを利用側で再計算せずに済む。 [組み立ての対応表](../reference/EDITING.md#依存モジュールからコンポーネントを組み立てる)

同じ SPG を分岐させる場合には割当元が対応の根拠になる。共有版を追跡し、一方で空モジュール、もう一方で公開仮引数を同じ番号に割り当てた。統合後に仮引数は6から8へ移り、モジュールは6を保持した。新しい仮引数に結び付けた保持例は統合後も合格した。この対応を外の利用側に提示する方式と、独立に組み立てたコンポーネントを対応付ける方式は、それぞれ系譜とローカル宣言から根拠を得る。

### 成果が満たす製品条件を改訂する

GTFS の停車表に出発時刻の下限を加えた。時刻が空の行は除き、24時以降を同じ運行日の経過時刻として扱う。構造操作で既存の停車時刻の型を再利用し、一回の走査で抽出 CSV と採用・除外件数を得た。固定した MBTA 原本の Blue では08:00で27,930行、21:00で5,436行を採用した。Red は08:00で61,228行、24:00で2,828行。独立した CSV 読取りで抽出と停留所名を照合し、Make・SQLite の対照とも成果が一致した。終盤に不正な時刻を加えると名前付きの既存出力と確定済みの成果の組を維持した。

WAVE では、整数 PCM のピークが16,384以下という条件を追加した。元 PCM との一致を後続のレイアウト検査とピーク計測に共通する前提とし、ピークとレイアウトの合格を成果の確定条件とした。既存のネイティブ入口を使い、独立した PCM 読取りと、Make・SQLite の対照で結果が一致した。サンプルを一件だけ変えて絶対値32,768にすると、新しい確定条件が候補を拒否し、前の WAVE と JSON を維持した。

macOS arm64 で時刻による抽出工程だけを比べた。対照の Rust も一回の走査で行を検査し、名前付き CSV と件数 JSON を作る。両方で終盤の不正時刻と標準出力の失敗時に既存ファイルを維持した。下表は CLI 起動から完了までの中央値で、試行順を交替した21対すべてで出力を照合した。 [Rust の対照に使った行読取り](https://github.com/rvo-jp/Mizume/tree/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/files/projection_rust)

| 路線と下限 | Mizume | Rust | 対ごとの比の中央値 |
| --- | ---: | ---: | ---: |
| Blue 08:00 | 14.24 ms | 12.67 ms | 1.13 |
| Red 24:00 | 23.73 ms | 20.62 ms | 1.15 |

これらの試作では、成果の生成、条件を計算するネイティブ処理、工程の配線を組み合わせて改訂できた。配線と確定条件は外から明示した。エージェントに残る判断や編集まで減るかは、既存の宣言から検査を選び直せる場合と、新しい製品方針を入力する場合を比べて確かめる。

出発時刻の抽出を既存の変換・比較 CLI から切り離し、同じ型付きの停車表解析を使うアプリにした。抽出側は固有の93ノードと、初期状態・時刻型・診断などの公開宣言を結び付けた。行解析の正本とその依存は Kernel が組み立て、二経路から同じモジュールに到達しても一つの宣言を使う。中間 SPG を開発ツールで作る試作も既存の取り込みで動いた。通常の CLI と MCP から同じ正本を使えるよう、コンポーネントへの固定参照を選んだ。 [行解析の正本](../../mizume/stdlib/gtfs_stop_time_rows.component.json)・[抽出 CLI](../../apps/gtfs-departure-window/README.md)・[依存の組み立て](../reference/EDITING.md#依存モジュールからコンポーネントを組み立てる)

比較 CLI は解析済みのレコードをそのまま使う。キー順序の診断を比較側に置くと、解析状態を比較専用レコードに写して復元する定義が不要になり、モジュールを分けた直後と比べて比較側の定義は61ノード減った。従来の保存例23件に加え、Red の69,426行から変更・削除・追加を一件ずつ作り、同じ集計と重複時の診断を照合した。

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

## 保存内容を照合する費用

Debian aarch64 では、同じサイズで元の更新時刻に戻した書き換えが同じ変更時刻も持ち、時刻による照合をすり抜けた。時刻を同一にする条件を明示した回帰テストで、内容照合が変更を検出し、既存ファイルを保持することを確認した。

macOS arm64 では、接続を開いて整数一つの変更を確定する時間が、約0.38 MBで16.8→21.0 ms、3.92 MBで79.2→127.2 ms、9.93 MBで210.9→348.0 msだった。各条件を順序を交互に7回測った中央値で、編集応答と保存後のハッシュは一致した。接続開始と確定で行う読み取りを減らす際も、内容の変更を検出できる条件を維持する。 [測定](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/snapshot-content-guard/results.json)

同じ9.93 MBのファイルをキャッシュに載せてから、処理系と同じ `sha2` で読みながら SHA-256 を計算すると30.2 ms、8 KiBずつ読み取るだけで1.0 msだった。Python の `hashlib.file_digest` で4.7 msとなり、ハッシュは一致した。各20回の中央値で、この環境ではハッシュの実装も主要な費用だった。 [費用の内訳](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/snapshot-content-guard/hash-probe.json)

同じ SHA-256 を計算する RustCrypto の実装を更新し、解析に実際に使ったバイト列を保存版の識別に結び付けた。macOS arm64 で約9.93 MBの SPG を開いて一件を照会する時間は191.1→143.1 ms、整数一つの編集を確定する時間は327.1→230.9 msだった。各条件の順序を交互にして8回測った中央値。照会応答と保存後の SHA-256 は両版で一致し、最大メモリ使用量は約54 MiBだった。SHA-256 の実装を維持したまま読み書きとハッシュ計算をまとめる試作では、同規模の編集時間は318.2→316.7 msだった。 [各試行](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/snapshot-content-guard/sha-backend.json)・[RustCrypto の実装](https://docs.rs/sha2/0.11.2/sha2/)

当時の再現コードを参照する。 [graph_memory](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/graph_memory.py)

## 保存直前に外部から変更する場合

macOS arm64 で、現行の照合が終わってから置換するまでの間に外部操作を入れた。`git switch`、`git restore --worktree`、ファイルへの直接書き込みはそれぞれ成功したが、Mizume の確定で同じ作業ツリーの変更が上書きされた。Git の `index.lock` を使うと切り替えと復元は止まったが、作業ツリーだけへの `git apply` は同じ位置に書き込めた。外部操作が `.mizume.lock` に従う場合は稼働中のセッションを検知し、別の Git 作業ツリーを使う場合は両側の変更を保持した。各条件は独立に3回繰り返した。 [結果](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/snapshot-write-race/results.json)

macOS のファイル名を交換する操作は、置換で取り除かれるファイルを受け取れる。ただし交換で inode の変更時刻も更新され、外部プロセスが開いたままの元のファイルへ書き続けることも確認した。パスを交換するだけで外部書き込み全般との競合を防ぐことはできない。 [Apple の交換 API](https://github.com/apple-oss-distributions/Libc/blob/main/include/unistd.h)・[Linux の交換 API](https://www.man7.org/linux/man-pages/man2/renameat2.2.html)

再現用のビルドでは、`Store::save` の `current_version` の照合直後に、環境変数 `MIZUME_STORE_TEST_BARRIER` が指すディレクトリへ `ready` を作り、`continue` を最大5秒待つ処理を入れる。通常の処理系には待機を追加しない。

当時の再現コードを参照する。 [store_race](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/store_race.py)


## XXH32 の公開 API での検証

公開済み実装から両側がそれぞれ別の既定値付き C 公開関数と保存例を作り、両側に関数 ID 713・保存例 ID 715 が割り当てられた。通常の Git マージから Mizume を呼ぶと、作業側の番号を保ったまま、同一性が異なる取り込み側 8 ノードを移した。保存例 494 件と独立 ABI 検査 960 件に合格した。取り込み側で前回の保存例の入力を再利用してもう一つの公開関数を追加し、もう一度統合すると、前回移した関数の番号を保ち、保存例 495 件と ABI 検査 1,080 件に合格した。別の試験では、各枝の保存例がすべて通っても、統合すると公開関数の値が 3 から 7 になる場合を作り、統合前の作業版を保持した。

二度目の統合結果を共有の基準版と比較すると、新しい 3 個の公開関数と 3 個の C 公開宣言を示す。取り込み側の親を `review` の基準に指定すると、割り当ての由来で番号が変わった 16 ノードを対応付け、作業側から加わった公開関数・C 宣言・保持例を各 1 件と判定した。別の統合試験では、移された関数と保持例を改訂すると、旧例を両版の元の関数 ID で実行して回帰を示した。番号が同じでも由来が異なる追加は別のノードとして扱う。 [親からのレビューの測定](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/branch-merge-review.json)・[レビューの比較条件](../reference/VERIFICATION.md#変更範囲と検証状況を確認する)

同じファイルの末尾に二つの転送関数を加える Rust・C++ 対照では、通常の Git は両方で競合した。Mergiraf 0.20.0 が統合した Rust は ABI 検査 960 件に合格し、同じ書き方の C++ は競合した。Git の `union` は両方でマージを完了したがコンパイル時に失敗した。C++ も独立する関数を別翻訳単位に置くと標準の Git で統合し、同じ 960 件に合格した。今回の差は、同じプログラムに属する新規の参照と保存条件を統合し、検査に通った版を Git に返せる点。成熟したソース側のツールや CI を含む開発費の比較は未計測。 [構造マージが対応する言語](https://mergiraf.org/languages.html)・[測定記録](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/branch-merge-trials.json)・[再現スクリプト](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/branch_merge_trials.py)

### 同じモジュールでの追加と削除

公開済みの XXH32 の同じモジュールで、片側が古い内部ヘルパーを削除し、もう片側が新しい C 公開関数を加えた。二つの親を持つ確定版からヘルパーの 3 ノードが消え、他の実装ノードと保存入力は同じだった。保存例 493 件と独立 ABI 検査 840 件に合格した。別の試験で、削除対象へ新規呼び出しを加えた場合、削除する機能の内部を別の枝で直した場合、保護付き要求を外した場合には確定しなかった。

### 公開関数の互換方針を統合する

取り込む枝に公開関数と保持付きの互換方針を加え、作業側で両方の番号を別のノードに割り当てた。統合で関数と方針に新しい番号を付け、方針の参照をその関数へ接続した。統合後に導入した回帰には、保存済みの方針で候補を選び、旧版から生成した新しい例と修復を確定できた。同じ関数に独立した有効方針が二件できる競合では、候補のグラフを拒否し作業側のスナップショットを保持した。 [統合と修復の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_branch_merge.py)

同じファイルに置いた従来方式では、Mergiraf が Rust の削除と追加を統合し、同じ 840 件に合格した。C++ はこの配置で競合した。異なる翻訳単位に分ける対照と、追加を扱う既存ツールの範囲は前節のとおり。 [検証記録](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/branch-retirement.json)・[再現スクリプト](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/branch_retirement.py)

### 各枝が単独で通る回帰を統合前に検出する

入力に二つの係数を掛ける関数を用意し、基準では両方を 0 とした。各枝で片方だけを 1 にすると、各枝は全入力で旧版と同じ 0 を返す。統合候補では両方が 1 となり、入力 0 の保存例は合格する一方、Kernel は 0 以外の反例を返して統合を拒否した。空白を含むサブディレクトリでも承認版を取得し、作業側のスナップショットを保持した。影響のない別関数を改訂した枝との組み合わせでは、同値性だけで正常に統合できた。 [統合試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_branch_merge.py)

### 後から加わった呼び出しに移行方針を適用する

片側で旧入口を呼べるモジュールと例外を定め、もう一方で旧入口を呼ぶ関数を追加した。二つの制限がある統合で19件、同じ枝の次の統合で1件を移行し、元の引数と承認済みの例外を保った。診断に表示する先頭の呼び出しだけでなく、該当する全箇所を処理する。制限と委譲契約が別々の親で承認され、両方を備える親がない試験では確定を拒否した。

ドライバーの `call_scope_replay` には適用した制限の ID、変更箇所数、根拠の委譲要求 ID が入る。変換は既定値・固定値・結果の投影・レコード化に対応する。引数の評価順や評価有無が変わり得る分岐・バイトパイプラインは対象外。後から書き込んだ引数やレコードにも統合時の割り当て元を付ける。変換後の型・構造・実行・証明のいずれかが未確認なら作業側を保持する。 [統合と拒否の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_branch_merge.py)・[QOI での三方式比較](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/QOI_PARAMETER_MIGRATION.md#並行開発で追加された呼び出しを統合する)

### 共通の伝播条件を組み合わせた変更に適用する

作業側が設定入口から中継への呼び出しを足し、取り込み側が中継に対象への呼び出しを足した。各枝は単独で条件を満たす。組み合わせると設定値が対象へ届かないため、Kernel は共通祖先で保持していた条件を適用し、中継に仮引数を 1 個追加した。元の設定入口と対象外の入口をネイティブで照合し、既存の公開試験も合格した。従来値以外を明示した場合と、条件を片側で初めて登録した場合は作業側を保持した。構造上は修復できても、片側が追加した公開試験に失敗する候補も拒否した。 [伝播条件の統合試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_parameter_flow.py)

### 演算子の競合を全入力の証明で解く試作

同じオペランドを保つ純粋な演算について、競合しない変更を両方取り込んだ二候補を比較した。可変長のシフトで分けた32ビット値を加算と排他的論理和で戻す例は、全入力で同値と判定できた。試作で統合した成果物は594入力に合格した。各枝で係数の片方が0でも、統合後に両方が1になって二候補が異なる例は拒否した。

この例の Rust と C++ は通常の Git で競合し、最適化後の関数も異なった。Kani と CBMC に両候補を渡す検査を用意すると、同じ同値性と統合後の不一致を判定できた。試作、対照のデータ、再現手順はローカルの `research/operator-equivalence`（`1e20f05`）にある。自動確定の条件を広げるには、候補の戻り値が一致するときに実行性能や資源消費をどこまで選択基準にするか定める。

## 発行応答の量を抑える

当時の19アプリをそれぞれ空のSPGから組み立て、接続の初期応答を含むMCP応答について `receipt:"summary"` の有無を比較した。全件の合計は70,311バイトから21,646バイトになった。`jsonl-sum` は7,777から1,138バイトになった。両方式で発行物のSHA-256、SPG、発行条件数を照合した。 [アプリごとの応答量](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/file-reports/delivery-receipt-bytes.json)

## MCP の型定義と通信量

独立した Draft 2020-12 検証器で、既存の編集例795件と照会・型の境界を検査した。 [編集型と実エージェントの検査](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/agent-wire-schema/results.json)・[照会・検証の検査](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/agent-wire-schema/query-tools.json)

整数補完の `describe` 応答は、完全な `apply` の51,870バイトに対して941バイトだった。37種類の編集と47種類のノードを照合し、個別照会と完全版の型は一致した。Paeth を補完する Codex CLI の試行では、個別と完全の両方で、照会と補完の2回で同じ確定版とネイティブ成果物を得た。同一バイナリ・同一指示で応答だけを切り替えた各3回では、累積入力中央値は93,931→91,698、キャッシュを除く入力の中央値は12,011→12,596。バイナリと指示の異なる対照では累積入力中央値が増えた。12成果物を libpng の4,096入力と独立の全16,777,216入力で照合した。 [局所スキーマと二種類の対照](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/agent-wire-schema/targeted-describe.json)

接続時に渡す定義は `--compact` で小さくなる。Codex CLI がツールを呼ばず答える試行では、全スキーマと簡潔な方式の初回入力は18,677と18,685トークンだった。Codex はツール検索が利用できる場合にツール情報の読込みを遅延する。観測はその設計と整合し、個々のモデルリクエストの内容は未観測。定義や応答の通信量に加え、同じ成果物を確定するまでのエージェントの判断と往復も比較する。 [初回の通信量](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/mcp-catalog-protocol.json)・[Codex の接続試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/mcp-catalog-codex.json)・[Codex の機能定義](https://github.com/openai/codex/blob/main/codex-rs/features/src/lib.rs)

当時のスキーマ検査には Python の `jsonschema` を用いた。Claude Code 2.1.330 では接続を確認し、上記の編集試行は Codex CLI 0.171.0-alpha.13 系で行った。 [比較評価](EVALUATION.md)

当時の再現コードを参照する。 [mcp_catalog](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/agents/mcp_catalog.py)・[mcp_wire_schema](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/agents/mcp_wire_schema.py)

## 承認条件と検証済み候補の引き継ぎ

統合試験では、正しい実行ファイルを作りながら新しい例を一件削除する候補を用意した。方針を設定した発行では要求を引き継ぎ、エージェントが承認引数を送らなくても削除をコンパイル前に拒否する。例を保持した候補は同じ条件で発行できた。別工程を持つ Rust・C++ でも、同じ固定承認を使えば省略を検出できる。 [既存方式を含む発行条件の校正](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/LZ4_COMPATIBILITY.md#提出された版を変更せずに発行する)・[固定承認の統合試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_plan.py)

macOS arm64 で、独立関数1万件のうち200件を編集し、前後各5回を計測した。承認の要求本文は12,382→95バイト、承認後の応答までの中央値は267.0→21.7 msだった。発行した実行ファイル、保存済み SPG と発行応答は一致した。保存版を同じリビジョンの別内容に置き換えた場合、方針と一時成果物を変えた場合、既存の出力先がある場合はそれぞれ拒否した。コンパイラを使えない状態では再ビルド経路が失敗し、保持した候補は検証済みバイナリで発行できた。 [測定](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/retained-preflight/results.json)・[再現コード](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/retained_preflight.py)

別の二コミットに固定した基準版と計画を使う計測では、基準の旧例1件を実行し、計画の2条件に合格した。独立関数1万件のうち200件と入口の式を編集し、計画の追加条件を1件保存する操作を、前後各5回比較した。事前検証の中央値は664→654 ms、承認後は672→24 ms、承認の要求本文は12,730→95バイトだった。応答と成果物と確定版は一致した。Git を呼び出せなくした対照では、再検証する経路は失敗し、保持した候補は事前検証の記録とバイナリで発行できた。計画の不足、基準版の外部ネイティブ宣言、事前検証後の方針変更は拒否した。数字はこの発行操作の範囲。 [各試行](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/retained-preflight/pinned.json)・[対照試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_preflight.py)

同じ規模の共有ライブラリでは、C 公開関数の承認済みの例と計画を検査した。各5回で事前検証の中央値は1,431→1,419 ms、承認後は1,469→24 ms、承認の要求本文は12,771→95バイトだった。バイナリと SPG、C の戻り値と観測記録を照合した。観測に記録された処理系のハッシュは実際に使った各バイナリと照合した。 [共有ライブラリの測定](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/retained-preflight/dylib.json)

PNG の Paeth 予測では、確定済みの出力条件と実行例を計画に含め、両方式を5回ずつ比較した。事前検証の中央値は2,379→2,398 ms、承認後は2,433→11 ms。承認時の Z3 起動は2→0回で、出力名の絶対パス以外の応答、確定版、成果物は一致した。libpng の4,096入力と独立した C 判定器の16,777,216入力に両方式が合格した。事前検証後にソルバーを使えなくした場合、保持した候補だけが発行できた。同点規則に不具合がある候補、および外部承認済みの証明記録を利用する候補の保持は拒否した。 [証明を含む発行の測定](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/retained-preflight/proofs.json)

Codex CLI 0.171.0-alpha.13.2 と `gpt-6.2-sol` の互換試験では、モデルが事前検証とハッシュによる発行を各1回呼び、確定版と実行結果を独立に照合できた。1件の疎通試験であり、モデル費用の比較は別の課題で行う。 [Codex の記録](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/retained-preflight/codex.json)

計測時の事前検証ハッシュを再現する組は、基準版 `374011c` と変更版 `e67fcdb`。現行の処理系で測り直す場合は、最初の引数にも同じ現行バイナリを渡し、編集を再送する経路と保持した候補を使う経路を比較する。

当時の再現コードを参照する。 [retained_preflight](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/retained_preflight.py)

Git で固定した条件の計測は、基準版に `42b4457` を使用し、同じ `retained_preflight.py` に `--pinned` を加える。共有ライブラリには基準版 `a40480d` と `--pinned --artifact dylib` を使う。

Paeth の計測は、基準版 `937573c` と変更版をビルドし、libpng の開発環境と `MIZUME_Z3` を用意して [retained_proofs](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/retained_proofs.py)（当時の引数 `/path/to/baseline/mizume /path/to/mizume`） を実行する。
