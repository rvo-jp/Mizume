# 変更のレビュー
<!-- authority: agent -->

変更範囲と保存条件への影響を調べ、承認した基準版と比較する。 [保存例の設定](VERIFICATION.md)・[回帰の修復](RECOVERY.md)・[検証結果の再利用](VERIFICATION_EVIDENCE.md)

## 変更範囲と検証状況を確認する

たとえば `mizume call candidate.spg.json review '{"base_commit":"HEAD","revision":2}'` で、作業ツリーの SPG を Git に保存した同じパスの版と比較できる。基準にする完全なコミット ID も指定できる。続きの照会では応答の `base_commit` を再指定して比較対象を固定する。Git の履歴がない場合は `{"base":"before.spg.json"}` を使い、同じディレクトリに基準版を置く。MCP にも同じ引数を渡せる。

応答には両版のリビジョン、ノードの追加・削除・更新件数、影響を受ける要求・公開境界・関数の件数が入る。包含と参照を両版で追い、呼び出し元とその要求まで辿る。既定の `section:"requirements"` では、要求を `added`、`removed`、`revised`、`affected` のいずれかで示す。`affected` は要求の定義が同じで、参照する部分に変更があったことを表す。`section:"requirement_changes"` で定義が変わった要求に絞れる。従来の版で保持されていた要求の改訂・削除件数は `impact.revised_or_removed_retained` に入る。要求や C 公開宣言を改訂した行の `changed_fields` は、期待値・入力・宣言上のシンボルなどが変わった箇所を示す。

影響の理由を一件詳しく調べるには `{"section":"impact_path","target":52}` を使う。`before` と `after` に、それぞれの版で対象から一つの変更箇所まで辿れる最短の依存経路を返す。途中の ID と関数などの名前を示し、長い経路は中央を省いて `omitted_steps` に数える。経路が見つからない側は `null`。変更された要求との直接リンクや、実行例が使う入口・読み取り上限が理由の場合も、その関係を示す。経路は静的な影響の手掛かりで、入力がその経路を実行するかは別の検証になる。

`section:"boundaries"` は実行入口、モジュールの公開関数、C 公開宣言を示す。`direct_requirements` は対応する関数を直接指定する要求・実行例の件数。たとえば C 公開宣言の行に実行例があっても、C ABI を通した外部利用側の試験結果は別に確認する。`section:"functions"` は影響を受けた関数の ID を返す。各ページは ID 順に最大 20 件で、続きがある場合は `next_after` を同じ `section` の `after` に渡す。比較中は基準版を固定し、最初の応答のリビジョンを指定する。

`section:"file_effect_changes"` では、影響を受ける公開関数、実行入口、C 公開宣言のファイル作用を両版で比較する。`file_effect_changes` に対象件数、パスへの可能な作用が増減した境界の件数、両版の未確認件数を返す。各行の `added_possible_access` と `removed_possible_access` に、該当する読み書きと引数位置を各最大4件、その作用にたどり着く根拠とともに返す。`argument:null` はパスの由来が不明な作用。外部呼び出しや Hole に到達する境界も行に載り、`unknown_before`・`unknown_after` に理由を示す。通常どおり `next_after` で20境界ずつ取得する。比較は可能な引数の由来を扱い、実行された分岐、同じパスが実際に指すファイル、保存された制約の合否は別に検査する。 [バイト頻度表での確認](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CHANGE_REVIEW.md#保存例を通るファイルの書き込み先変更を示す)

公開 SPG 関数の戻り値を全入力で比較するには、`review` に `section:"equivalence"`、候補版の関数 ID `target`、承認した完全な `base_commit` を指定する。`base_target` は基準版の同じ関数の ID。対象は同じ署名の純粋な関数。入出力と内部値には `i32`、`i64`、`bool`、`size` と、それらをフィールドに持つレコードを使える。レコードはフィールドの ID と型で照合する。不変の `i32_table` は範囲外の既定値を含めて検証する。宣言順を変更しても比較でき、フィールドを追加・削除した場合は署名が異なる。承認版と候補版が同じ手順でバイトビューを走査する場合は、1バイト更新の同値性から走査全体を検証できる。 更新関数の仮引数の宣言順が変わった場合も、各呼び出しが状態と現在のバイトを渡す先に従って比較する。対応しないループ、再帰、外部 C 呼び出しに到達すると `unsupported` と該当ノードを返す。実行環境の `PATH` に `z3` を用意するか、`MIZUME_Z3` に実行ファイルの絶対パスを指定する。ソルバーが未導入または十分な時間内に判定できない場合は `inconclusive`。`equivalent` は対応する SPG の演算モデルで、両版の戻り値が異なる入力がないことを表す。`different` には両版でネイティブ実行を確認した `inputs`、`baseline_result`、`candidate_result` が入る。統合で番号が移ったレコードの値は、双方を候補のフィールド ID で表示する。 [比較の設計と限界](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SCALAR_COMPATIBILITY.md)

引数なしの初期化関数から開始するバイト帳票では、初期値、任意の状態とバイトに対する更新結果、最終出力の一致から、入力全体の結果の一致を導ける。更新が異なる状態には実際の初期値から到達できない場合がある。公開結果が異なる入力を確かめられない場合は未確定を返す。 [バイト帳票を構築する](FILE_FOLDS.md#バイト列とファイルで同じ計算を使う)

`review` の `section:"postcondition"` は、`target` の入力と戻り値に対し、完全な `base_commit` の公開関数 `base_predicate` がすべての入力で真になるかを調べる。条件関数には対象と同じ引数に続けて結果を渡す。スカラーとレコードを使う純粋な計算を対象にする。`postcondition.status` が `violated` の場合は、対象と条件をネイティブで再実行した反例 `inputs` と `result` を返す。同じ条件を発行や統合で検査するには、保持要求に `postcondition` を保存する。 [永続化と確定時の検証](RESULT_CONTRACTS.md#承認した出力条件を確定に使う)・[出力条件の実証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/RESULT_POSTCONDITIONS.md)

繰り返し検査する比較は `preserve_result_from` として保持要求に保存できる。検証付き確定や発行では、保存した条件を照会と別に依頼する必要はない。 [全体・フィールド単位の結果の保持](RESULT_CONTRACTS.md#承認した戻り値の互換性を発行条件にする)・[受理範囲の改訂](RESULT_CONTRACTS.md#受理範囲の改訂で既存の結果を引き継ぐ)・[フィールド対応の復旧](RECOVERY.md#承認済みのフィールド対応を復旧する)

保存例を通った変更でも、保持した戻り値の同値条件に反例がある場合は `recover {}` を使える。承認版から公開関数一つを直し、依存する公開入口の条件も確かめられた場合は、確定リビジョンと修復した `restored_expression` または `restored_affine_body` を返す。発行する場合は、そのリビジョンと空の `edits` を `deliver` に渡して検証済みの成果物を生成する。 [確定条件と診断](RECOVERY.md#git-履歴から参照版を選んで回帰を直す)

`section:"prior_c_abi"` は両版に宣言された C 公開関数をシンボル名で対応付ける。旧宣言の保存、名前の消失、名前を保ったシグネチャ変更、新しい名前を数える。消失、宣言変更、仮引数の対応変更がある行を `items` に最大20件ずつ載せる。引数の型の違いは先頭 4 件、引数数は宣言上の数で、バイトビューはポインタと長さをまとめて 1 個と数える。旧形式の `arity` は `i32` の引数と戻り値を持つ宣言として比較する。同じ追跡系統の同じ関数で、同じ仮引数の並びだけが変わり、Cの宣言が維持された場合は `changed_parameter_bindings` に数える。行の `arguments` はCの物理引数位置、値・アドレス・長さの別、基準版と候補の仮引数IDを最大4件示す。これは割り当ての変更の報告で、旧版の結果との一致判定は保存例や独立したC利用側の実行で行う。

同じ MCP 接続で Git の基準コミットと候補のリビジョンを固定すると、静的比較の結果を再利用する。候補を確定し直すか、別の基準コミットを指定すると比較を更新する。実行を指定した旧例は、その照会で実行する。

`checked.static` は両版の静的妥当性検査の結果で、Hole や判断待ちの構造条件は `pending` に数える。要求の `native_example` は実行例の有無を表し、結果は `verify` で取得する。`verify` の厳密モードで未解決のファイル効果や委譲条件がある場合は、要求 ID と `pending_condition` を返す。保持された条件については同じ診断が `deliver` の事前検証と確定を止める。ファイル読み取りの上限は実行時の条件として表示する。自由記述の要求の充足、外部利用側の互換性、変更の意図は独立したレビュー対象となる。

両版で ID を追跡している場合は共通の系統を要求し、割り当ての由来でノードを対応付ける。統合などで番号が変わったものは `relocated_nodes` に数え、該当行の `id` は候補での番号、`base_id` は基準版での番号になる。削除されたノードの番号が候補の別ノードと重なる場合は、行の `id` をレビュー内だけの照会キーとし、基準版の番号を `base_id` に返す。続きの取得には常に `next_after` を使う。`identity:"node_numbers"` の場合は、同じプログラムの版を選んだことを利用側で確認する。

`section:"prior_summary"` では、基準版で保持され、候補で改訂または削除されたネイティブ例を一括実行する。公開関数の戻り値に加え、実行入口の終了コードと出力ファイルを旧版の入力・期待値で照合する。`prior_summary` に合格・不一致・判断不能・未実行の件数、`items` に合格以外の先頭 4 件までを返す。`section:"prior_examples"` は同じ対象を 20 件ずつ検証する。実行環境に適用できない旧例は `not_run`、異常終了などで結果を取得できない行は `inconclusive`。旧振る舞いの変化を意図して許可したかはレビュー担当が判断する。 [旧例の弱体化の再現](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CHANGE_REVIEW.md#基準版の例を候補で実行する)

同じ接続や両版の比較で観測を再利用できる場合がある。発行担当が保存した旧観測も参照できる。 [レビューでの再利用](VERIFICATION_EVIDENCE.md#レビューで旧版の実行を再利用する)・[承認した旧観測](VERIFICATION_EVIDENCE.md#承認済みの旧実行結果を引き継ぐ)

両版で同じ分岐契約が確認できる場合は、直接の保持例の `bool` 入力から実行する枝を求める。その枝が純粋で、処理と推移的な依存が同じ場合、`affected` と `preservation` の旧例の再実行から省き、`unchanged_dispatch_examples` に件数を示す。条件の改訂、依存の差し替え、C 入口や呼び出し元を介した例は通常の影響範囲から選ぶ。どちらかの版の対象関数が外部 C に依存する場合も、選ばれなかった枝からリンク時に初期化処理が入り得るため通常の影響範囲を使う。 [分岐だけを変えた測定](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CHANGE_REVIEW.md#実行する分岐で旧例を絞る)

`example_scope:"affected"` では、定義が同じでも構造上の影響を受ける基準版の保持例を含める。`example_scope.selected` は選んだ件数、`outside_impact` は今回の影響範囲に入らなかった基準版の保持例の件数。関数例は呼び出し・差し替えを含む参照から範囲を求め、実行ファイルの例には選択した入口やファイル読み取り制約の変更も反映する。追加した条件や保持対象外の例まで確認するには、別途 `verify` を使う。 [XXH32 の選択検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CHANGE_REVIEW.md#定義が同じ旧例を選んで実行する)

どちらかの版で外部 C に依存する動的ライブラリでは、一つの公開シンボルに影響する変更があれば、同じ成果物にある他の C 公開シンボルの保持例も実行する。ライブラリの初期化処理を共有するため、別の公開シンボルの実装が同じ場合でも読み込み時に影響し得る。この規則で追加した旧例の件数を `example_scope.shared_library_examples` または `preservation.shared_library_examples` に示す。 [ライブラリ全体で起こる初期化の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/CHANGE_REVIEW.md#同じ動的ライブラリを読む公開入口)

`section:"prior_rules"` では、候補で改訂・削除された保持要求のうち、旧版の委譲、ファイル効果、読み取り上限の条件を候補で確認する。合格、違反、Hole や経路の追跡が未解決の状態、対象が変わって検査できない状態を返す。入力例の再実行は `prior_summary` を使う。

読み取り上限は、候補の実行入口でコード生成に使う制約から、引数別の上限と全体の累計が旧条件を守るかを計算する。たとえば、入口全体で 8 バイトまでという条件は、二つのパス引数の累計をそれぞれ 4 バイトまでにしても満たす。`read_limits` は調べた `total`、緩和された `widened`、入口や引数が対応しない `unavailable` の件数を返す。`items` には不合格と未確認を先に最大 4 件載せ、候補の範囲は `effective_max_bytes` または `unbounded:true` で示す。ここでの不合格は、宣言から生成される上限が広がったことを示す。実装がその量を実際に読み込むかは、独立した入力で確認する。 [読み取り上限の意味論](FILE_POLICY.md#上限を適用して改訂を検証する)

`prior_summary` と `prior_examples` で `compare_baseline: true` を指定すると、同じ旧例を基準版でも実行する。各行の `baseline` にその結果、`comparison` に両版の判定を返す。ネイティブ実行の関数 ID は各版のものを使う。基準版で合格し、候補で期待値に反した例が `regression`。`fails_in_both` は両版で不合格だった例で、同じ出力や原因を意味しない。`resolved` は候補で合格に変わった例、`passes_in_both` は両版で合格した例。実行できないか結果が判断不能だった場合は `baseline_unchecked` または `candidate_unchecked` になり、両方が該当する場合は候補を優先する。一括応答の `baseline_comparison` に分類別の総数が入り、最大 4 件の事例は回帰、未確認、両版の不合格、解消の順に表示する。旧条件の変更が依頼で許可されたかはレビューで判断する。

`section:"preservation"` は、旧 C 公開宣言、改訂・削除された旧構造条件、構造上の影響範囲に入る保持例の両版実行を一度に確認する。`preservation.status` は、旧宣言の削除や型変更、旧構造条件の違反、基準版で合格した旧例の不一致があれば `failed`。保持要求そのものの改訂、判断待ちの構造条件や Hole、両版で不合格の例、実行できなかった例などが残れば `needs_review`。`passed` は今回の範囲に該当する問題が観測されなかったことを表し、旧例が 0 件のときも返り得る。`items` には宣言、旧構造条件、旧例、保持要求の改訂から最大 2 件ずつを載せる。個別の続きは対応する照会で取得する。新規条件は `verify`、未記録の要求と外部利用側の動作は別の受け入れ検証で確認する。

### C 公開入口の旧例との差を確認する

旧例で C 公開入口が返したレコードに値の差がある場合、`review` の `prior_examples`・`prior_summary`・`preservation` と発行拒否の `release_preservation.items` は `c_output_differences` を返す。`lengths` は差のある長さを C の引数順に最大4件表示する。`argument` は公開 C 宣言の0始まりの引数位置、`parameter` は Mizume 関数の0始まりの引数位置。`field` は候補がその位置に使うフィールド ID、`expected` は旧例がその位置に要求する値、`actual` は候補の実測値。C の戻り値にも差があれば、同じ三項目を `returned` に返す。出力バイトだけに差がある場合は既存の `observation.outputs` を参照する。

C 公開宣言の差が同じ結果レコードの長さの割り当てに限られ、旧例の回帰をその割り当てだけで説明できる場合、発行拒否の `release_preservation.checks.c_output_slot_edits`、または `review` の `preservation.c_output_slot_edits` に最大4件の `replace` 編集を返す。変更対象ごとに、候補の実測値を承認版の引数位置に戻した場合の結果を、既に合格したものも含めて選択済みの旧例すべてと照合する。出力バイトの違い、未確認の旧例、承認された例外がある場合は候補を返さない。再試行では、候補の算出に使った同じリビジョンと編集列にこの編集を追加し、同じ承認情報を指定した `deliver` で発行物を再検証する。診断を返した操作では編集を適用しない。
