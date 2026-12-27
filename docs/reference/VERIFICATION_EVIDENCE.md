# 検証の証拠を引き継ぐ
<!-- authority: agent -->

観測や証明がどの入力、確定版、処理系、承認環境に結び付くかを定める。現在の版をどう検査するかは [受け入れ条件](VERIFICATION.md)、発行候補そのものを保持する操作は [同じ接続での発行](DELIVERY.md#同じ接続で保持した候補を発行する) を参照。

## 同じセッションで検証結果を再利用する

MCP とシェルの `verify`、JSON Lines の `{"op":"verify","reuse":true}`、MCP とシェルの `apply` の `verify:true` と `reuse:true` では、直近の検証で得たネイティブ実行の観測を使える。関数例では要求ノードと、対象関数・依存の差し替え・推移的な呼び出し先を比較し、構造が同一で正常終了した観測を再利用する。

差し替えを使わない直接の関数例では、同じ保持契約で分岐することを両版で検査し、その入力で選ぶ委譲先と推移的な依存が同一で副作用がなければ、反対側の変更後も観測を再利用する。この判定では、両版の関数がどの枝からも外部 C を呼ばないことを確認する。実行環境が外部 C に依存する例と、C 公開シンボルを経由する例は再実行する。同じ SPG にある他の関数の外部依存は、分離した直接試験の観測に影響しない。

実行ファイルでは、入口の読み取り上限も含め、生成する LLVM IR とリンクするファイル用ランタイムが同じ場合に限る。外部 C をリンクする実行ファイルは再実行する。入口から到達しない関数やレコード型の変更では、これらが変わらなければ再実行を省ける。引数と初期ファイルが共通の条件ごとに、すべての要求ノードと先の合格結果を照合し、新規・変更・不合格の条件が一つでもあればその入力は再実行する。`reused_function_checks` と `reused_executable_checks` はそれぞれ再実行を省いた要求数。構造・型・参照は毎回検証する。

再利用は処理系の同じセッションの直近の一版に限る。セッションを開き直す場合や、`reuse` を省略する場合は改めて実行する。同じセッションでもバックエンドの実行環境を変更した場合は、再利用を省いて検証する。修復・統合操作と `deliver` は各操作が発行する版をネイティブ実行で検証する。 [CLI の測定](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/HISTOGRAM_BENCHMARK.md#変更のない実行条件を再利用する)

同じ接続で `verify` に記録された全入力の証明でも、承認コミット、旧関数または述語、現在の公開関数とその推移的な依存が同じ場合は合格を再利用する。モジュールを指定した条件では、承認された各公開関数が引き続き同じモジュールから公開されていることを確認する。 `reused_result_equivalence_checks` と `reused_postcondition_checks` は再利用した判定数で、0 件なら省略する。全件表示では対応する判定に `reused:true` が付く。相違、判断不能、未検証の条件は改めて証明する。 `deliver`、修復、Git の統合と履歴復旧では接続内の証明記録を引き継がない。

変更した共通の呼び出し先について、純粋な計算として全入力の結果が等しいと直接証明できれば、その箇所を同じ依存として扱い、利用側の証明を再利用できる。候補は4箇所以上から呼ばれる関数で、同値性と事後条件の検査でそれぞれ最大2関数を追加比較する。同値性を確立できない場合は利用側を通常どおり検査する。

## レビューで旧版の実行を再利用する

`base_commit` を指定した同じ MCP 接続で `preservation`、`prior_summary`、`prior_examples` の旧例を再照会する場合は、`"reuse":true` を使える。同じ Git 基準と候補リビジョンでは、同じ例の比較が完了した合否を各版で最大 4,096 件保持し、`reused_native_examples` に再利用した基準版と候補版の件数を返す。C インポートを含む版と、異常終了・未実行の例は問い合わせのたびに検査する。候補を確定し直したとき、比較する Git コミットを変更したとき、新しい接続では再実行する。ツールチェーンやホストの状態を変えた場合は、`reuse` を省略して観測を取り直す。 [XXH32 の繰り返し照会](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CHANGE_REVIEW.md#旧例の概要から個別例を調べる)

両版を比較するとき、純粋な公開関数の直接例を基準版で完了し、候補で同じ入力、依存の差し替え、型と依存する全ノードを確認できれば、一回の観測を両版で使う。該当件数は `shared_function_examples`、個別例は `baseline_shared:true` で示す。この照合は `reuse` の指定や過去の接続の状態に依存しない。外部 C の実行と実行ファイルの例はそれぞれ元の版の順序で実行する。 [別の接続を使った比較](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CHANGE_REVIEW.md#同じ純粋関数の観測を両版で共有する)

## 承認したソルバーの結果を別のプロセスに引き継ぐ

管理された環境で `MIZUME_Z3` に Z3 の絶対パスを設定し、`mizume record-proofs project.spg.json` の成功時の標準出力を保管する。同値性と事後条件を最初から照合し、合格したときだけ、ソルバーが反例なしと判定した SMT 照会の SHA-256 を記録する。記録は最大16,384照会。具体的な入力でのネイティブ試験や発行の承認は別に実施する。

後続の検証、確定、発行、統合で利用するときは、承認担当が `MIZUME_APPROVED_PROOF_RECEIPT` に記録ファイルの絶対パスを、`MIZUME_APPROVED_PROOF_RECEIPT_SHA256` に承認したファイルの SHA-256 を設定する。両方の設定と記録を候補の作成過程から独立して管理する。SHA-256 は承認したファイルを指し、記録に書かれた証明結果の根拠は先の検証環境にある。承認した記録の改変、処理系や Z3 の実行ファイルの差し替えには `invalid_proof_receipt` を返す。

Kernel は構造・型・参照と承認条件を通常どおり照合し、判定式全体と探索方式の指定が一致する場合にソルバーの起動を省く。記録にない式は通常どおり検証する。具体的な入力のネイティブ試験や発行先の検査にはこの記録を使わない。CLI の `call` と MCP では再利用した場合に、省いた起動数 `reused_solver_checks` と記録の `approved_proof_receipt_sha256` を返す。別プロセスを対象にするこの指定と、同じ接続内で検証を引き継ぐ `reuse:true` は独立して使える。 [発行・改変・反例の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/review/test_result_proofs.py)

## 承認済みの旧実行結果を引き継ぐ

実行環境を管理する側は、新規の `verify` に `export_baseline_evidence:true` を指定して、`baseline_evidence` の内容を SPG と同じディレクトリの JSON ファイルに保存できる。対象は合格した保持例のうち、純粋な公開関数を直接呼び、出力バッファと依存の差し替えを使わない例。1件から65,536件までを記録する。外部挙動や現行版の発行結果は別に検証する。

記録と SPG を同じ Git コミットに入れ、管理者が承認した**完全なコミット ID**、JSON ファイル名、`compare_baseline:true` を `prior_examples` または `prior_summary` の `review` に渡す。読み取るのは指定コミット内の通常ファイル。記録を使う側でも SPG、Mizume 実行ファイル、Clang の版表示、実行ターゲットを照合する。観測を作った環境と承認者への信頼は、コミットを選ぶ側が担う。 `reuse:true` はそれぞれ別の実行方法で指定する。

```json
{"base_commit":"0123456789abcdef0123456789abcdef01234567","section":"prior_summary",
 "example_scope":"affected","compare_baseline":true,"baseline_evidence":"verified-baseline.json"}
```

利用できた旧例の数を `baseline_evidence.used`、個別例を `baseline_recorded:true` で示す。その例で双方の関数とすべての依存が一致すると `baseline_shared:true` が付き、一方でも異なれば候補を実行する。有効な記録に含まれない例は通常どおり比較する。`deliver` は承認された基準と候補をネイティブで検査する。 [観測の検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/review/test_review_evidence.py)

C 公開入口の結果を引き継ぐ場合、承認側で `verify` に `export_library_evidence:true` を指定する。処理系が検証用の共有ライブラリを組み立て、その同じファイルの SHA-256 と合格した保持例の ID を `baseline_evidence.library` に返す。対象は結果を照合し、出力バッファがある場合はすべてに期待するバイト列を指定した C 公開入口。C が更新する長さをレコードで受ける場合は、例で指定したレコードのフィールドと出力バイトを記録する。旧例を候補に適用する際の長さの対応は C の引数位置で決まり、内部フィールドの並び順とは独立している。旧版に固定した外部アーカイブが後の環境で使えない場合も、その検証時点の結果を比較に引用できる。 `review` は旧例に `baseline_recorded:true`、記録全体に `baseline_evidence.library_sha256` を返し、候補の C 入口を実行する。最新環境で旧版を再現できるかの確認には、記録を使わない通常の比較を使用する。発行する実ファイルは `deliver` で検証する。

発行したライブラリの記録が必要な場合は、`deliver` に `export_library_evidence:true` を指定する。発行方針がライブラリの種別を固定していれば `artifact` を省略できる。要求で種別を指定する場合は `dylib` または `static_archive` を使う。発行に成功した応答に、実ファイルの SHA-256 と、発行後に保存されたリビジョンの SPG に対する `baseline_evidence` が含まれる。対象となる保持例がそろわなければ確定前に失敗する。承認側は SPG と記録を同じコミットに保存し、配布ファイルを別の場所から取得した際は `library.sha256` と照合する。

発行時に旧観測を適用するには、`deliver` の `preserve_from` に承認済みコミットの完全な ID、`baseline_evidence` にそのコミットに保存した JSON ファイル名を指定する。発行条件は旧観測に含まれる例を引用し、候補として発行するライブラリで条件を照合する。承認版の ABI、構造条件、追加の発行計画は通常どおり検査する。使用した記録と件数は `preservation.baseline_evidence` に入り、今回の発行物の新しい記録を出力する場合は `export_library_evidence:true` を併用できる。

旧例で C 公開入口が返したレコードに値の差がある場合、`review` の `prior_examples`・`prior_summary`・`preservation` と発行拒否の `release_preservation.items` は `c_output_differences` を返す。`lengths` は差のある長さを C の引数順に最大4件表示する。`argument` は公開 C 宣言の0始まりの引数位置、`parameter` は Mizume 関数の0始まりの引数位置。`field` は候補がその位置に使うフィールド ID、`expected` は旧例がその位置に要求する値、`actual` は候補の実測値。C の戻り値にも差があれば、同じ三項目を `returned` に返す。出力バイトだけに差がある場合は既存の `observation.outputs` を参照する。

C 公開宣言の差が同じ結果レコードの長さの割り当てに限られ、旧例の回帰をその割り当てだけで説明できる場合、発行拒否の `release_preservation.checks.c_output_slot_edits`、または `review` の `preservation.c_output_slot_edits` に最大4件の `replace` 編集を返す。変更対象ごとに、候補の実測値を承認版の引数位置に戻した場合の結果を、既に合格したものも含めて選択済みの旧例すべてと照合する。出力バイトの違い、未確認の旧例、承認された例外がある場合は候補を返さない。再試行では、候補の算出に使った同じリビジョンと編集列にこの編集を追加し、同じ承認情報を指定した `deliver` で発行物を再検証する。診断を返した操作では編集を適用しない。

処理系を更新した場合は、同じネイティブターゲットで得た旧記録を `allow_toolchain_change:true` で明示的に使える。既定では、処理系または Clang の照合情報が異なる記録を拒否する。更新を許した場合も、承認した SPG、記録の形式、ネイティブターゲットを検査し、照会または発行が選んだ旧例を新版で実行する。純粋関数でも処理系が異なる場合は旧観測を新版の結果に流用しない。記録を用いた応答に `toolchain_changed:true` が付く。
