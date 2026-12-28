# 成果物の検証と発行
<!-- authority: agent -->

候補を作り、承認済みの条件を照合し、検証に使用した成果物を発行する。Mizume 処理系自体を配布する手順は [配布と検証](../guide/RELEASE.md)を参照。

## 通常の発行と再試行

`deliver` は `revision`、`apply` と共通の `edits` と任意の `call_policy`、`build` と共通の `output` を受け取る。既定の `artifact:"executable"` には終了コード条件が少なくとも 1 件、`artifact:"dylib"` と `artifact:"static_archive"` には C 公開宣言を対象にした実行例が少なくとも 1 件必要。静的アーカイブは、その `.a` をリンクして検査する。指定した成果物を作業領域で作り、全ネイティブ試験が合格すると確定する。応答には `revision`、`inserted`、`verified_requirements`、確定前後の構造差分 `changes`、発行結果 `artifact` が入る。`artifact.status` が `published` なら `artifact.output` に検証した成果物がある。開始時に出力名が使用済みの場合、検証に失敗した場合、SPG を保存できなかった場合は、その編集を取り消す。 [静的アーカイブの発行](NATIVE_LINKS.md#確定版の-c-公開関数を静的アーカイブにする)

承認済みのリリースを継承する場合は `preserve_from` にその完全な Git コミット ID を指定する。今回の保存条件の検査に加え、確定予定の版に対して `preservation` と同じ旧契約の検査を行い、`passed` の場合に発行する。基準版からの回帰があれば `release_preservation_failed`、条件の改訂や未確認事項が残れば `release_preservation_needs_review` を返し、編集も発行も取り消す。診断には基準 ID、件数、少数の事例が入る。 [C の長さや戻り値に差がある場合](CHANGE_REVIEW.md#c-公開入口の旧例との差を確認する)

新しい要求を実装前に承認する場合は、同じ SPG に保持付きの実行例・委譲・ファイル条件を保存し、そのコミットの完全な ID を発行時の `plan_from` に指定する。計画版には、まだ合格していない実行例や Hole があってよい。候補で各条件の ID と内容を照合し、実行または静的検査で満たしたことを求める。`planned_requirements` に計画の ID と確認件数を返す。条件の消失・改訂・未確認は `planned_requirements_unmet` として発行・確定を取り消す。自由記述だけの保持要求は `manual` に数え、別途判断する。計画には機械で確認できる条件が一件以上必要。承認済みの旧版も守る場合は、`preserve_from` と `plan_from` を併用する。発行する側が承認した ID を指定する。 [発行と取り消しの試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_plan.py)

計画条件の消失や書き換えは、ネイティブコンパイラを起動する前の `stage:"plan"` で検出する。`matched` は候補にそのまま残る条件数。この段階で止まったときの `satisfied` は 0 件。残った条件の合否は `stage:"verification"` で確認する。保存した復旧方針 `preserve_reference:true` も計画条件に含み、同じ定義と有効な対象が残ることを確認する。実際の復旧では、保存例と参照版の観測を使う。 [早期拒否と復旧方針の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_plan.py)

同じ MCP 接続で発行候補を検証してから承認する場合は、対象を満たす実行ファイルを `retain_preflight:true` で保持できる。承認後の `deliver` には、検証結果のハッシュを `publish_preflight_sha256` に指定する。 [同じ接続で保持した候補の発行](#同じ接続で保持した候補を発行する)

旧契約の一部を意図して改訂する場合は、両コミットに加えて候補版の要求 ID を `revise_requirements` に最大 64 件指定する。各 ID に対し、旧版の保持条件と、同じ対象・検査種別で内容を更新し承認済み計画どおりに合格した保持条件を照合する。発行結果の `preservation.approved_revisions` に対象を記録する。ほかの旧契約と C 公開宣言にも通常の照合を適用する。対象の除去、検査種別の変更、未確認の条件はこの操作では承認できない。 [許可した改訂と対象外の回帰を区別する試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_plan.py)・[LZ4 の再発行](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/LZ4_COMPATIBILITY.md#固定値の正当な改訂を発行する)

1つの対象に結び付く多数の条件をまとめて承認する場合は、両コミットに加えて `revise_requirements_for` に候補版の関数・公開宣言などの対象 ID を一つ渡す。Kernel が旧版でその対象だけに結び付いた保持要求から、承認計画で内容が変わった条件を選ぶ。対象と検査種別が同じで、候補の条件が計画に含まれて検証に合格することを要求する。対象内の削除や検査種別変更、該当条件がない指定は拒否する。両方の選択方法を併用できない。結果の `preservation.approved_revision_scope` は対象、件数、先頭4件までの要求 ID を返す。 [大量の改訂と別対象の回帰を区別する試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_plan.py)

### 出力候補の検査実装を改訂する

`preserve_from` で保持された `verify_candidate` の実装や引数のデコードが変わる場合は、候補と同じ検査実装および引数の割当てを含む承認版を `plan_from` に指定する。`revise_requirements` に発行条件のIDを渡すか、`revise_requirements_for` で入口を指定する。要求ノードの文面が同じでも、検査の改訂だけを承認できる。この場合も旧版の保存例、入出力の保護、他の保持条件を検査する。発行担当が承認を管理する環境では、同じ指定を環境ポリシーで固定できる。 [発行時に承認を固定する設定](DELIVERY_POLICY.md#発行に使う承認を環境で固定する)

保持した検査について、`review` は検査関数と到達するコード・型、検査へ渡す公開引数のパーサーと選択肢を承認版と比較する。検査関数や引数の消失・変更を報告し、実装の変更は関連する保存例にも結び付ける。`preservation.output_verifier_revision` は基準版・候補版の要求 ID、候補の検査関数 ID、承認状態 `approved` を示す。承認の選択がない場合は `deliver` が `release_preservation_needs_review` と `stage:"plan"` を返し、計画にある検査が候補と異なる場合は `unapproved_output_verifier` を返す。比較は SPG の構造に基づくため、挙動を維持した改訂でも承認の対象になる。 [実行時の候補検査](FILE_PUBLICATION.md#検査してから候補を発行する)

候補版の旧実行例には、発行予定の実行ファイルを使う。引数、事前ファイル、期待する終了コード・出力ファイルが現在の試験と同じ場合は、同じ発行操作で得た合格を再利用する。旧条件が異なる場合は、この実行ファイルを旧条件で実行する。基準版は、基準コミットのアーカイブと実行ファイルで確認する。 [版を区別した検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_archive.py)

動的ライブラリを発行する場合も、候補版の C 例は発行予定のライブラリをロードして実行する。旧例は公開名とシグネチャが対応する候補の入口で確認する。要求 ID、入口、引数、戻り値と出力バッファの期待値が一致する場合は、同じ発行操作の合格を再利用する。旧条件が異なる場合は、発行予定のライブラリでその条件を検査する。基準版は基準コミットのアーカイブとライブラリで確認する。新旧条件の照合後に、同じファイルを指定パスで利用できるようにする。 [C の例を指定する方法](VERIFICATION.md#公開関数の戻り値を保存する)・[発行ファイルと観測の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_archive.py)

編集を含むときは SPG の保存後に成果物を発行する。確定直後に他のプロセスが出力名を取得した場合などは、確定したリビジョンと `artifact.status: "failed"`、`artifact.diagnostics` が返る。応答を受け取る前にセッションが切れた場合は、再接続して `overview` のリビジョンと出力先を確認する。

発行担当が承認した旧ライブラリの観測を使える。 [指定方法と再検査の範囲](VERIFICATION_EVIDENCE.md#承認済みの旧実行結果を引き継ぐ)

発行を再試行する際は、確定したリビジョンと同じ承認条件、新しい出力名を `deliver` に渡し、`edits:[]` を指定する。保存済みのリビジョンと SPG を維持し、発行候補そのものを最初から検証する。開発と発行を別工程にする場合も同じ操作を使える。発行担当が提出版のリビジョンを指定し、信頼する設定から旧版と計画の承認 ID を渡す。 `build` は確定版から開発用の成果物を生成し、`status:"built"` を返す。保存した動作例が失敗する版でも、コンパイルに成功すれば生成できる。引き渡す工程では `deliver` の `artifact.status:"published"` を確認し、`artifact.sha256` を受け渡したファイルと照合できる。 [別工程での LZ4 の発行](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/LZ4_COMPATIBILITY.md#提出された版を変更せずに発行する)

`apply` と `deliver` に `"receipt":"summary"` を指定すると、確定後の応答には `verified_requirements_count` で合格した実行条件の件数を返す。`deliver` の構造差分は `change_counts` に追加・削除・更新の件数と入口の変更の有無を返す。発行結果、リビジョン、挿入 ID、操作の結果、旧契約と計画条件の判定は合わせて確認できる。条件や差分の ID が必要な操作では `"receipt":"full"` を使うか、この指定を省略する。失敗例の要約は `"diagnostics":"summary"` で指定する。 [診断の内容](VERIFICATION.md#保存した条件を実行する)

旧 C 出力の比較が [長さの割り当てを戻す編集](CHANGE_REVIEW.md#c-公開入口の旧例との差を確認する) を提示した場合も再検証できる。再試行では、候補の算出に使った同じリビジョンと編集列にこの編集を追加し、同じ承認情報を指定した `deliver` で発行物を再検証する。

## 発行環境を設定する

発行する成果物の種類、承認済みの基準・計画、資源上限をホスト側で決める場合は [発行環境の設定](DELIVERY_POLICY.md) を使う。外部の観測器や呼び出し系列を発行条件にする場合は [ネイティブの発行検査](NATIVE_PROBES.md) を参照。

## 候補の比較と選択

### 確定前に発行候補を比較する

`deliver` に `dry_run:true` を指定すると、一時領域で候補をビルドし、通常の発行と同じ承認・互換条件・ネイティブ試験を実行する。合格の `artifact.status` は `verified`。この候補と発行済み成果物には、検証に使ったバイト列の `artifact.sha256` が付く。Kernel は検証後と発行直前に一時成果物を照合する。応答の `revision` は確定版、`candidate_revision` は候補に割り当てた版を示す。候補の比較は同じ基準版から行え、発行時は選んだ編集を通常の `deliver` に送る。 [同じ発行条件で候補を比較する試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_preflight.py)

発行環境で `MIZUME_RELEASE_POLICY` を設定している場合、合格した試行は `preflight_sha256` と `artifact.sha256` を返す。正式発行で `expected_preflight_sha256` に前者を指定すると、基準と候補の SPG、発行方針ファイル、プロジェクト内の出力名、ビルドした成果物の内容が試行時と一致することを要求する。いずれかが変わった場合は確定前に `release_preflight_changed` を返す。`expected_preflight_sha256` は `dry_run:true` と併用できない。承認は発行担当が管理し、ハッシュは試行した候補と正式発行の一致を確かめるために使う。正式発行では通常の検証を実行し、発行直前に成果物のハッシュも再照合する。出力名を含める前に取得したハッシュを使う場合は、現行の処理系で事前検証を行う。 [一致と不一致を確かめる試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_preflight.py)

識別子追跡のある候補に新しいノードが残る場合、事前検証は `preflight_allocation_nonce` も返す。正式発行では `expected_preflight_sha256` とともに同名の引数として渡す。Kernel は乱数、基準版と候補を使って割当元を再現し、確定する SPG のハッシュを事前検証に照合する。独立に行った事前検証は別の乱数を使う。値の省略は `release_preflight_allocation_required`、別の値や別の候補では `release_preflight_changed` を返し、確定と発行を止める。 [別プロセスから確定する回帰試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_preflight.py)

ハッシュを作るときも、開いたセッションの基準版と保存済みの SPG を照合する。この時点で版が異なる場合は `release_preflight_changed` となる。

畳み込みの任意の最適化には Z3 の処理量制限と2秒のプロセス上限を適用する。事前検証と正式発行で証明の成否が異なり、成果物も変わった場合はハッシュの照合で拒否する。 [再検証中にソルバーを停止した対照](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FILE_FOLD_SCHEDULE.md#発行の再検証で同じ最適化を選ぶ)

#### 同じ接続で保持した候補を発行する

ホストが発行方針を指定した MCP 接続で、`dry_run:true` と `retain_preflight:true` を指定すると、合格した候補とネイティブ成果物を一件保持する。応答の `retained_preflight:true` を確認したら、発行する候補のハッシュだけを同じ接続の `deliver` に送る。

```json
{"publish_preflight_sha256":"<事前検証の preflight_sha256>"}
```

Kernel は保持したリビジョン、保存済み SPG、発行方針、出力先、成果物の SHA-256 を照合し、事前検証で指定した名前で発行する。検証済み候補を使うため、編集、割当の再指定、再ビルド、保存例の再実行を省ける。保持を指定した別の候補が合格すると差し替わる。同じバイナリでも出力名が変われば承認ハッシュが変わり、取り替え前のハッシュは `preflight_not_retained` を返す。接続を閉じると候補を破棄する。

SPG の確定後に出力先が競合したり、配置直前に発行方針の不一致が分かったりした場合は `artifact.status:"failed"` と `artifact.retry_retained_publication:true` を返す。出力先と発行方針の条件がそろったら、同じ接続で元の `publish_preflight_sha256` を送る。Kernel は確定後の SPG、承認方針、成果物のハッシュを照合し、同じ成果物の配置を再試行する。SPG の確定は一度だけ行う。配置に成功するまで、確定版の `native_probe.event_contract` や `baseline_evidence` は返さない。

ホストが完全な Git コミット ID で基準版と受け入れ計画を固定した場合は、`preserve_from` と `plan_from` の検証結果も保持できる。事前検証でその場で証明した同値条件と事後条件も引き継ぐ。

承認した静的アーカイブを使う場合は、発行方針に `retain_native_preflight:true` と `native_headers` を設定する。候補の外部 C 宣言を承認済みヘッダーと照合し、候補と基準版をそれぞれの確定したアーカイブで検証する。承認後はこの成果物と事前検証時の観測を使うため、アーカイブの配布元が利用できなくなっても発行できる。ホストがこの設定を選ぶ場合は、検証から発行までに変わり得る実行環境の条件を発行工程で扱う。承認済み観測ファイル、`history_independent`、外部から読み込んだ承認済み証明記録を使う発行は通常の経路で検証する。 [静的アーカイブの発行試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_archive.py)

ホストが `native_probe.retain_preflight:true` を指定すると、事前検証の外部プローブの結果も保持する。承認ではプローブを再実行せず、検査時と同じバイナリを発行する。この設定は、検査時点の観測を承認する場合に使う。発行直前の環境や外部システムを確かめる試験では通常の再検証を使う。事前検証の応答には確認結果を返し、次版で承認に使う `native_probe.event_contract` は発行成功時に返す。[外部プローブの発行試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_probe_events.py) [外部プローブの設定と検査契約](NATIVE_PROBES.md)

#### 一回の要求で選択して発行する

発行担当が承認した `native_probe` が結果列や区間を検査する場合、`deliver` の `selection` で2〜8候補を比較し、契約を満たす候補が一つなら発行する。ホストの発行方針で `plan_from` を固定した場合は、その計画の保存条件でも一意の候補を選べる。各候補の編集は、確定版に共通の `edits` を適用した作業版から始まる。編集には `insert`、`replace`、`remove`、`set_entry`、`set_requirement_retained` を使える。共通分と個別分を合わせて、候補ごとに256件まで。候補名は一意とし、計測値の名前とともに1〜48文字の ASCII 英数字またはアンダースコアを使う。

発行条件の検査実装をホストの計画で承認した場合、異なる検査実装を含む候補は `rejected` として記録し、同じ要求の残りの候補を照合する。検査実装が承認と一致した候補も、旧版の保持条件と保存例を検証してから選ぶ。

生成したケースと改訂結果は、同じ承認版を使う一回の候補選択の中で再利用する。候補ごとに生成器の実行ファイルのハッシュ、公開入口、ABI、継承するビューを確認し、候補のバイナリを実行して全条件を照合する。再利用の範囲は一回の要求内。 [fmt の候補選択での測定](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FMT_STATE_REVISIONS.md#一回の候補選択で承認データを再利用する)

```json
{"revision":4,"output":"encoder.dylib",
 "edits":[{"op":"replace","id":20,"node":{"kind":"i32","value":2}}],
 "selection":{"candidates":[
   {"name":"reuse","edits":[{"op":"replace","id":27,"node":{"kind":"i32","value":0}}]},
   {"name":"split","edits":[{"op":"replace","id":27,"node":{"kind":"i32","value":1}}]}]}}
```

承認済みの検査が計測値を返す場合は、`selection.metric` に項目名を渡して合格候補の単独首位を選べる。小さい値を選ぶ既定の `min` から変更するには、`selection.direction:"max"` を指定する。負荷や計測のばらつきは、承認した検査側で扱う。

各候補に通常の発行条件を適用する。同値条件や事後条件を破る反例が確認できた場合と、最後まで実行できた保存例の結果が期待と異なる場合は、その候補を比較から除く。検査用実行ファイルが正常終了して観測がそろい、契約違反を確認した場合も同様。数値で比較するときは、検査用実行ファイルが失敗の終了コードと指定した計測値を返した候補も比較から除く。除外した候補の `diagnostics` には確認できた違反を返す。承認計画の条件が改訂されている場合、証明が未確定の場合、観測の欠落や形式不良、選んだ計測値の欠落、構造や型の検証エラー、異常終了、期限切れがある場合は、選択を中止して確定・発行を保留する。

合格候補がなければ `release_selection_rejected` となる。承認済みの観測で複数が合格した場合と、数値による比較で首位が同点の場合は `release_selection_tied` となる。応答の `release_selection` には各候補の判定、選択した名前、計測値で選んだ場合の項目と値が入る。承認ファイルと確定版、候補のハッシュを発行直前に照合し、検証した候補のバイナリを使う。`expected_preflight_sha256` は候補選択には使えない。 [選択と発行の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_selection.py)・[cJSON の三版の比較](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/CJSON_SORT_POLICY.md#承認から発行版を一回の要求で選ぶ)

ホストがプローブで `retain_preflight:true` を許可した場合は、`selection` と `dry_run:true`、`retain_preflight:true` を一緒に送ると、比較した結果と選択された候補を同じ接続で保持する。ハッシュは確定前の候補と成果物に加え、選択に渡した引数と比較結果にも結び付く。発行担当は `release_selection` を確認し、`publish_preflight_sha256` だけを送って発行する。検査と比較は繰り返さない。

`receipt:"summary"` を指定すると、通常発行と同じように、確認した保存例・全入力の同値条件・事後条件の ID をそれぞれ件数で返す。候補を保持した場合は、発行時にも事前検証で選んだ応答の粒度を使う。

## プログラムに保存する発行条件

実行条件に加えて全入力の互換性を求める場合は、承認した基準や述語を [結果の契約](RESULT_CONTRACTS.md) に記録する。承認済みの旧版の実行結果を使う場合は [証拠の作成と照合](VERIFICATION_EVIDENCE.md#承認済みの旧実行結果を引き継ぐ) を参照。
