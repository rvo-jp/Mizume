# 契約に従った実装の補完
<!-- authority: agent -->

確定済みの契約や保存した観測を使って、未決定の式や呼び出し先を補完する。保持する条件の意味は [公開関数の結果を制約する](RESULT_CONTRACTS.md) を参照。

## 委譲契約から公開ラッパーを作る

作業版または MCP の `apply` の編集に `{"op":"implement_delegation","requirement":23}` を渡すと、Kernel がその要求にある保留中のラッパーを作る。公開関数・仮引数・戻り値ノードの ID を維持し、委譲先の呼び出しと転送引数、指定された既定値または結果変換を組み立てる。応答の `implemented_wrappers` は作った件数。MCP では `verify:true` を指定して保存済みの実行条件も確定前に検査できる。

フィールドを選ぶ委譲契約には `inherit_examples:true` を指定できる。Kernel は委譲先の保持例のうち、そのフィールドの期待値が保存され、依存の差し替えを使わない例を選ぶ。各公開入口へ、出力バッファの観測を含む入力と、そのフィールドの期待値を移す。同じ入口・入力・期待値の組は一件にまとめ、追加件数を `inherited_examples` に返す。すでに実装した入口にも、後から追加した条件を同じ操作で引き継げる。C 公開宣言を対象にした例は、`verify:true` または `deliver` でその C 入口から検証する。

保留状態と検証の意味は [後続リビジョンでの委譲契約](EDITING.md#後続リビジョンでの委譲契約) を参照。

## 固定した等式から戻り式を作る

`{"op":"complete_pinned_result","requirement":48}` は、固定済みの事後条件から公開関数の結果 Hole を埋める。条件は、観測する戻り値と、観測する入力だけを渡した純粋で停止する計算への呼び出しを比較する等式。要求に記録した束縛から、Kernel が元の引数やレコードの項目を読み、既存の計算を呼ぶ式を組み立てる。計算の本体はその関数で管理する。

`{"op":"complete_pinned_result","module":"ledger"}` は、モジュール名または ID だけで、その公開関数の結果 Hole を一括で埋める。各関数に適用する固定済みの等式と保持条件を、関数およびモジュールの両方から取得する。レコードの保持元が同じ場合、変更できるのは全条件が許した項目。計算に必要な条件が足りない場合や保持元を一意に決められない場合は、該当箇所を示し、一括編集を確定しない。完成済みの結果式は引き継ぎ、補完した版を確定する前に保存条件を検査する。

等式の対象がモジュールの場合は、現在公開されている関数のうち結果が Hole のものを一度に補完する。役割で入力を選ぶと、各関数内の引数の並びに合わせて束縛できる。対象モジュールと補完件数は `completed_pinned_result.module` と `completed_functions` に返す。

戻り値の一項目を選んだ場合は、同じ型のどの入力を残りの項目の元にするかを、対象関数の `keeps_fields` に記録する。例外がその項目だけで、元の入力を一意に選べるときに、元の値を部分更新する式を作る。手書きの本体は維持する。入力だけでは値が決まらない条件や、残りの項目をどこから引き継ぐか決められない場合は診断を返す。

複数の項目を一度に構築するには、`requirement` に `keeps_fields` の条件 ID を渡す。Kernel は `except` の各項目について、対象関数とその公開モジュールに適用され、対象から計算を呼び出せる保持済みの等式を使う。等式が見つからない項目には `pinned_result_field_unresolved` を返す。関数固有の等式を先に候補とし、候補を選んだ後も、適用される全条件が同じ結果を許すことを確定前に照合する。更新対象が空なら入力レコードを返す。保持条件がモジュールを対象とする場合は、現在公開している結果 Hole を一括で埋める。各関数が使う元のレコードは役割から選ぶ。`completed_pinned_result.completed_fields` は関数ごとに補完した項目数。

対応する等式は `i32` の `equal`、`i64` の `i64_equal`、`size` の `size_equal`。補完を含むトランザクションは、`apply`、発行、JSON Lines の `commit` のいずれでも、確定前に全入力の保持条件と保存例を再検証する。違反や未確定の検査がある場合は保存版を変更しない。等式を指定した場合の `completed_pinned_result` は条件、補完した関数、参照した計算、部分更新の場合は項目の ID を返す。 [固定した述語と観測の指定](RESULT_CONTRACTS.md#述語を部品と一緒に配布する)

## 保存した条件から呼び出し先を選ぶ

`{"op":"complete_call","function":52,"library":14}` は、関数 52 の戻り値の Hole を、モジュール 14 の公開関数への呼び出しで埋める。対象には空の本体と、直接呼び出した場合の保持済み戻り値例、承認した戻り値同値性、または承認した事後条件が必要。引数を宣言順で転送でき、同じスカラー型またはレコード型の結果を返す公開関数を最大8件まで検査する。通常の候補は純粋で、Hole がない。作業版、MCP とシェルの `apply`・`deliver` で使用し、合格した場合は `completed_call` と検証済み要求 ID を返す。

空の転送関数を実行入口自身に置くか、その入口から呼ぶ場合は、ファイル処理を行う候補も使える。入口に、パス引数ごとの読み書きだけを許す保持条件と、終了コード・ファイルを検査する保持例を用意する。Kernel は外部 C 呼び出し、出力引数への書き込み、Hole がある候補を除き、入口と影響先のファイル作用を検査してから、保存したネイティブ例を実行する。たとえば検査モードの読み書きを禁ずる条件を同じ入口に保存できる。確定した応答は `eliminated_by_file_effects` に作用違反で除いた件数を返す。候補が全滅した場合は、確認した作用違反があれば `file_effect` に対象・操作・パス引数を返す。静的条件は引数の役割を照合し、ファイル内容は保存例の範囲で検査する。

保存条件に合格した候補が一つあり、判定できなかった候補がなければ確定できる。複数が合格したときは `ambiguous_synthesis` と候補 ID を返す。候補の保存例に同じ入力で異なる観測があれば、`call_synthesis.separating_example` に入力元の要求 ID と各結果を付ける。承認した結果を `derive_example` で対象関数の新しい条件にして再試行できる。異常終了や時間切れは `synthesis_inconclusive` となる。判定の根拠は指定モジュールの候補と保存条件。 [XXH32 での検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/API_MIGRATION.md#保存例から既存の実装を選ぶ)

ネイティブ実行で未判定になった場合、`call_synthesis.native_failure` に最初の該当候補のID、候補照合または承認済み観測の再生、実行段階と状態を返す。直接呼び出しとC公開入口を区別し、両方を含む一括実行には `mixed` を返す。個別に実行した入力には対応する要求IDを一つ付ける。外部作用のため評価を開始できなかった場合は、その段階だけを示す。未判定の候補全体は `inconclusive` で確認できる。

保存例で区別できない純粋な関数候補が2～8件ある場合は、必要に応じて一つの入力で異なる戻り値を得られるかを Z3 で調べる。3件以上では、同じ戻り値になる候補の最大数が小さい入力を優先する。見つけた入力は各候補のネイティブ実行で照合し、`call_synthesis.computed_example` に `inputs` と `returns` を返す。各戻り値には候補の `function` と `actual` が付き、3件以上では一つの回答の後に残りうる最大数 `max_remaining` も返す。全候補の戻り値が全入力で同じと証明したときは `equivalent_results:true` を返し、実装の選択を保留する。ソルバーなし、未対応の式、期限切れでは証明済みと扱わない。 [4候補の PNG 比較](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/RESULT_POSTCONDITIONS.md#四候補を二つの質問で選ぶ)

`apply`・`deliver` では、`complete_call`、`complete_affine`、`complete_integer_holes` のいずれか一つを、対象関数の保持例に続けて編集配列の最後に置ける。先行する編集には、対象関数を直接指す、実装差し替えを指定しない保持結果例の `insert` または `derive_example` を使う。`complete_call` では、対象関数の結果証明や事後条件の `insert` も使える。順番や対象が違うと `invalid_edit` に該当する編集の位置と補完対象の関数 ID を返す。条件の保存と補完は一度に確定する。 [PNG の同点判断](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/RESULT_POSTCONDITIONS.md#候補を区別する入力を求める)

`preserve_result_from` の保持要求を影響先から選び、各候補の転送先について承認した結果と照合する。判定不能の候補が残った場合は `synthesis_inconclusive` に候補 ID と理由を返す。合格時の `equivalence_trials` は同値性を個別に照合した候補数、`eliminated_by_equivalence` はそこで相違を確認した候補数。空のスカラー転送関数では、最初に確認した反例を残りの転送先にも一括で試せる。確認した不一致だけを除き、件数を `eliminated_by_shared_counterexample` に返す。ほかの保存例があるプロジェクトでは、それにも合格した候補が一つに決まれば確定する。 [QOI での実装選択](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SCALAR_COMPATIBILITY.md#承認した振る舞いから実装を選ぶ)

`complete_call` は、引数と結果をそのまま渡す既存の純粋な転送関数も更新できる。既存の呼び出しと引数の ID を維持し、対象や影響先の結果条件または事後条件で、転送先を一つに決める。対象のフィールドや受理範囲を指定した結果条件も使える。呼び出し元で得た反例は、そのまま候補関数の入力には使わない。新しい対象関数の保持条件を追加する場合は、同じ `apply` または `deliver` の `edits` で `complete_call` の前に置く。確定時は保存した結果条件と事後条件も検査する。

`postcondition` を保持した場合は、各候補の結果を承認した条件関数と組み合わせ、反例を確認できた候補を除く。候補ごとの判定数は `postcondition_trials`、除いた件数は `eliminated_by_postcondition` に入る。保存例、同値性、事後条件が併存する場合はすべて成立する候補に限って確定する。事後条件だけで選択できる場合もあり、合格が複数または判断不能が残る場合は選択を保留する。 [PNG の同点規則での検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/RESULT_POSTCONDITIONS.md#png-の同点規則から実装を選ぶ)

### 承認した旧バイナリで候補を絞り込む

対象の空関数を指す C 公開宣言があり、そのシンボルが旧ライブラリで動く場合、`complete_call` に `native_oracle:{file,header,sha256,export}` を渡せる。プロジェクトディレクトリから旧ライブラリと対応するヘッダーを指定し、承認したライブラリの SHA-256 と C 公開宣言の ID を渡す。対応する引数と戻り値は `i32` と `size`。要求者が承認した信頼できるライブラリを使う。

初めの保持例や証明で候補が複数残ると、Kernel は出力が分かれる入力を求め、ネイティブで確認した各候補の値を旧ライブラリの観測と照合する。旧ライブラリの SHA-256 を読み込み前に確認し、観測ごとに別プロセスで同じ結果を得ることを確かめる。一意になれば、新しい結果を C 公開宣言の保持例として保存し、選んだ実装で再実行してから確定する。`completed_call.native_oracle` に旧ライブラリの SHA-256、各保持例 ID と残候補数を返す。

実測値を返す候補がなければ `native_oracle_disagreement` に入力、候補の値、`oracle_result` を返す。区別する入力を確認できない場合も確定を保留する。この観測は選んだ入力についての根拠であり、旧実装との全入力の同値性を要求する場合は、対応する証明が必要になる。 [観測と確定の統合試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/compatibility/lz4/test_lz4_ring_selection.py)

## 保存例からアフィン式を構築する

`complete_affine {function}` は、引数が0～16個の `i32` で、戻り値が `i32` の空の公開関数を対象にする。式の範囲は定数と各引数の定数倍の和。32ビットでラップする演算を使う。対象関数に直接付いた保持例を最大128件使い、この範囲で係数が一意なら型付き Hole を埋める。保存済みの条件をネイティブ実行で照合し、`completed_affine` に定数と引数順の係数を返す。

矛盾があれば `inconsistent_affine_examples` で拒否する。係数を一意に決められない場合は `underdetermined_affine_expression` と、`affine_synthesis.independent_inputs_needed`、`witness.inputs`、まだ両立する二つの式の出力例を返す。出力例のほかにも条件を満たす値がありうる。`witness.inputs` で承認された値を得て、保持例の追加を先に、`complete_affine` を最後に送ると、条件と構築を一つのトランザクションで確定できる。 [SQLite の実測](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/AFFINE_SYNTHESIS.md)

`complete_affine` に完全な Git ID の `reference_commit` を指定すると、承認済みの同じ公開関数を原点と各単位ベクトルで実行し、必要な保持例を Kernel が取得する。候補の関数は既に純粋な実装を持つ場合にも置換できる。関数・引数・C 宣言の ID を維持し、生成した式が承認版と全入力で同じ結果を返すことを検証する。結果が違う場合や証明できない場合は `affine_reference_unproved` で拒否する。合格時は同値性の要求を保存し、`completed_affine.reference` に参照コミット・要求 ID・追加した例数を返す。

## 承認版の結果を保ちながら整数の Hole を埋める

`complete_integer_holes` は `apply` の単独編集、または対象関数の直接の保持例に続く最後の編集に置く。`function` は承認版と現行版の同じ公開関数を指す。引数は0〜4個の `i32`、戻り値は `i32`。同じ関数の中にある `i32` の Hole を1〜6個 `holes` に列挙し、各値の許容範囲を包含端の `min` と `max`、承認版を完全な Git ID の `reference_commit` で指定する。

Kernel は候補の演算と分岐を保ちながら、承認版と結果が異なる入力を求め、候補の値を絞る。全入力で同じ結果を返すと確認できた候補を、保存例と残りの証明を検査して確定する。`completed_integer_holes` に `assignments`、比較に使った `counterexamples` の件数、引き継いだ要求 ID と参照コミットを返す。同じ振る舞いを持つ複数の割当は、許容範囲と既存の要求の下で候補になりうる。

`predicate` に承認版の公開関数 ID を指定すると、出力条件を使って値を決める。条件関数は対象の各引数と最後に `i32` の結果を受け取り、`bool` を返す。この経路は、条件を承認した時点に存在しない新規関数にも使える。条件を満たさない入力を求め、すべての入力で条件が成立する割当を選ぶ。

対象関数と、そこへ到達する純粋なスカラー関数の保存例も探索に使う。呼び出し元で行う引数・結果の計算を含め、観測した入口から評価する。`i32` と `u32` が直接対応する C 公開例も扱う。対象に近い入口から最大32件を集め、同じ関数・入力・戻り値の組はまとめる。依存の置換や、記号的に扱えないループを含む例は通常のネイティブ検証で評価する。選んだ割当は全保存例と残りの証明でも検査する。合格時は条件関数とコミットを保持した `postcondition` を保存する。`completed_integer_holes.predicate` はその条件関数の ID。 [Paeth 予測関数での実証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/INTEGER_HOLE_SYNTHESIS.md#出力条件から新規関数の同点規則を決める)

戻り値が許容範囲内で一意に定まることを要求する場合は `require_unique_result:true` を指定する。別の割当で結果が変わる入力が存在しないと全域で証明できれば、`completed_integer_holes.unique_result:true` を返す。一意性の判定は、その作業版の実装の骨格と許容範囲に対して行う。後続の確定で検査する条件は、保存した `postcondition` と既存の保持要求。異なる結果の二候補が承認した条件、既存の保存例と証明に通った場合は、確定せず `integer_holes_ambiguous` を返す。`result_equivalence.inputs` は二候補を区別する入力で、`baseline_result` と `candidate_result` はネイティブで確認した両候補の値。必要な値を選び、その入力の直接の保持例を同じ `apply` の先頭に置くと、例の追加と補完を一括で確定できる。保存例に失敗した候補はその診断を返し、曖昧と判定しない。 [不完全な仕様から判断に必要な一件を取り出す試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/INTEGER_HOLE_SYNTHESIS.md#未決定の戻り値だけを質問する)

複数の `i32` 入力を使う一部の式では、実装と承認済み述語で同じ結果になる入力をまとめて探索する。Kernel が上位ビットを観測できないことを証明した場合だけ入力を絞る。入力が絞れない場合や、その探索では判定できない場合は全幅の入力で検査を続ける。 [証明と測定](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/INTEGER_HOLE_SYNTHESIS.md#証明で探索する入力を絞る)

指定の構造で扱えない場合は `integer_holes_unsupported`、許容値のどの組み合わせも反例を満たせない場合は `integer_holes_incompatible`、探索や全域検証を完了できなければ `integer_holes_unresolved` で確定を拒否する。探索回数とソルバーの実行時間には上限がある。 [試作と対照](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/INTEGER_HOLE_SYNTHESIS.md)

## 互換性を保つバイト更新を選ぶ

既に実装済みのバイト走査に直接の `preserve_result_from` がある場合は、`complete_call {function,library}` で1バイト更新だけを置き換えられる。 `function` は走査全体の公開関数。 `library` は同じ更新署名の純粋な候補を公開するモジュールで、最大8関数が対象になる。Kernel が現在の走査から呼び出し位置と引数を取得する。全入力に対する承認済みの結果と、そのほかの検証を満たす候補が一つの場合に確定する。結果の `completed_call.call` は同じ ID で更新したノード。複数候補や確認できない候補があると確定を保留する。 [CRC32C の候補選択](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SCALAR_COMPATIBILITY.md#複数の更新候補から互換なものだけを選ぶ)

確定済みの保持要求を通じて同じ走査の更新を使うファイル入口も、今回の編集で委譲契約・対象や入口関数の宣言・引数・本体を変更していなければ、同じ候補に切り替える。ファイル側では対応する呼び出しの ID、実引数、評価順を保つ。入口とその利用側に付いた検証条件も候補の判定に含める。応答の `completed_call.refreshed_file_reports` は切り替えた入口数。別の走査が同じ更新関数を使っていても、その走査はそのまま使える。 [ファイル投影の契約](FILE_FOLDS.md#バイト列とファイルで同じ計算を使う)

新規構築で1バイト更新をすでに選んだ場合は、`implement_byte_fold {function,update}` を使う。対象は `(State, byte_view) -> State` の空の本体と戻り値の Hole。更新は `(State, i32) -> State` の完成済みで作用を持たない関数を指定する。Kernel がバイト順の走査を作り、`implemented_byte_fold.call` に更新の呼び出し ID を返す。既存の版がなくても使え、保存済みの結果例は `verify:true` または発行時に照合する。

同じ署名と直接の保持条件を持つ空関数では、戻り値を Hole にして `complete_call {function,library,byte_fold:true}` を送る。Kernel が初期状態、添字、ループ、バイトの読み取り、選択した更新への呼び出しを組み立てる。呼び出し ID に加え、埋めた戻り値の ID を `completed_call.hole` に返す。候補が一意に決まらない場合は空関数を維持する。 [CRC32C の生成](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SCALAR_COMPATIBILITY.md#空の関数に走査を組み立てる)

## 保存例から条件分岐を組み立てる

`{"op":"complete_dispatch","function":52,"library":14,"flag":51}` は、空の公開関数 52 の `bool` 仮引数 51 の値に応じて、ライブラリの純粋な公開関数へ委譲する。残りの仮引数を同じ順で受け取り、同じスカラー型を返す関数が最大 8 件まで候補になる。両方の `bool` 値について、対象関数を直接呼ぶ保持例を合計 2〜64 件指定する。

Kernel は保持例の入力からフラグを除いて候補をネイティブ実行し、真と偽でそれぞれ一つに絞る。候補の組み合わせを一つずつ実行せず、同じ候補関数の同じ引数は結果を共有する。採用した呼び出しと分岐を構造として生成し、たどり着く場合にだけその呼び出しを実行する。元の関数、仮引数、Hole の ID を維持し、全保存例に合格したとき `completed_dispatch` と検証した件数または ID を返す。MCP では単独の編集として使う。

`retain_delegation` に要求文を指定すると、フラグと両方の委譲先を保持契約として保存し、`completed_dispatch.delegation_requirement` に ID を返す。保持する `delegation` は `flag`、`when_false`、`when_true` に対応する ID を持つ。保持する `delegation` は `flag`、`when_false`、`when_true` に対応する ID を持つ。後の変更では、指定したフラグで分岐し、残りの引数を順に渡して、その枝の指定先を一度呼んだ結果を返すことを静的に検査する。委譲先を事前に指定する場合は、対象の Hole と `delegation:{"flag":51,"when_false":40,"when_true":41}` を保存し、[`implement_delegation`](#委譲契約から公開ラッパーを作る) を使う。

候補が複数残った値について、反対のフラグ値の保存入力で候補が異なる場合は、`ambiguous_dispatch` に `from_requirement`、`flag_position`、設定する `flag_value`、候補の戻り値を提示する。その入力に望む結果は要求者が決め、`derive_example` で保存できる。候補の中に検査し切れないものがある場合は `dispatch_inconclusive` を返して確定を見送る。 [XXH32 の再現](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/benchmarks/API_MIGRATION.md#保存例から二つの分岐を完成させる)
