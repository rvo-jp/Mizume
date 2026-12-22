# 成果物の検証と発行
<!-- authority: agent -->

候補を作り、承認済みの条件を照合し、検証に使用した成果物を発行する。Mizume 処理系自体を配布する手順は [配布と検証](../guide/RELEASE.md)を参照。

## 通常の発行と再試行

`deliver` は `revision`、`apply` と共通の `edits` と任意の `call_policy`、`build` と共通の `output` を受け取る。既定の `artifact:"executable"` には終了コード条件が少なくとも 1 件、`artifact:"dylib"` と `artifact:"static_archive"` には C 公開宣言を対象にした実行例が少なくとも 1 件必要。静的アーカイブは、その `.a` をリンクして検査する。指定した成果物を作業領域で作り、全ネイティブ試験が合格すると確定する。応答には `revision`、`inserted`、`verified_requirements`、確定前後の構造差分 `changes`、発行結果 `artifact` が入る。`artifact.status` が `published` なら `artifact.output` に検証した成果物がある。開始時に出力名が使用済みの場合、検証に失敗した場合、SPG を保存できなかった場合は、その編集を取り消す。 [静的アーカイブの発行](C_INTEROP.md#確定版の-c-公開関数を静的アーカイブにする)

承認済みのリリースを継承する場合は `preserve_from` にその完全な Git コミット ID を指定する。今回の保存条件の検査に加え、確定予定の版に対して `preservation` と同じ旧契約の検査を行い、`passed` の場合に発行する。基準版からの回帰があれば `release_preservation_failed`、条件の改訂や未確認事項が残れば `release_preservation_needs_review` を返し、編集も発行も取り消す。診断には基準 ID、件数、少数の事例が入る。

新しい要求を実装前に承認する場合は、同じ SPG に保持付きの実行例・委譲・ファイル条件を保存し、そのコミットの完全な ID を発行時の `plan_from` に指定する。計画版には、まだ合格していない実行例や Hole があってよい。候補で各条件の ID と内容を照合し、実行または静的検査で満たしたことを求める。`planned_requirements` に計画の ID と確認件数を返す。条件の消失・改訂・未確認は `planned_requirements_unmet` として発行・確定を取り消す。自由記述だけの保持要求は `manual` に数え、別途判断する。計画には機械で確認できる条件が一件以上必要。承認済みの旧版も守る場合は、`preserve_from` と `plan_from` を併用する。発行する側が承認した ID を指定する。 [発行と取り消しの試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_plan.py)

計画条件の消失や書き換えは、ネイティブコンパイラを起動する前の `stage:"plan"` で検出する。`matched` は候補にそのまま残る条件数。この段階で止まったときの `satisfied` は 0 件。残った条件の合否は `stage:"verification"` で確認する。保存した復旧方針 `preserve_reference:true` も計画条件に含み、同じ定義と有効な対象が残ることを確認する。実際の復旧では、保存例と参照版の観測を使う。 [早期拒否と復旧方針の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_plan.py)

同じ MCP 接続で発行候補を検証してから承認する場合は、対象を満たす実行ファイルを `retain_preflight:true` で保持できる。承認後の `deliver` には、検証結果のハッシュを `publish_preflight_sha256` に指定する。 [同じ接続で保持した候補の発行](DELIVERY.md#同じ接続で保持した候補を発行する)

旧契約の一部を意図して改訂する場合は、両コミットに加えて候補版の要求 ID を `revise_requirements` に最大 64 件指定する。各 ID に対し、旧版の保持条件と、同じ対象・検査種別で内容を更新し承認済み計画どおりに合格した保持条件を照合する。発行結果の `preservation.approved_revisions` に対象を記録する。ほかの旧契約と C 公開宣言にも通常の照合を適用する。対象の除去、検査種別の変更、未確認の条件はこの操作では承認できない。 [許可した改訂と対象外の回帰を区別する試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_plan.py)・[LZ4 の再発行](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/LZ4_COMPATIBILITY.md#固定値の正当な改訂を発行する)

1つの対象に結び付く多数の条件をまとめて承認する場合は、両コミットに加えて `revise_requirements_for` に候補版の関数・公開宣言などの対象 ID を一つ渡す。Kernel が旧版でその対象だけに結び付いた保持要求から、承認計画で内容が変わった条件を選ぶ。対象と検査種別が同じで、候補の条件が計画に含まれて検証に合格することを要求する。対象内の削除や検査種別変更、該当条件がない指定は拒否する。両方の選択方法を併用できない。結果の `preservation.approved_revision_scope` は対象、件数、先頭4件までの要求 ID を返す。 [大量の改訂と別対象の回帰を区別する試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_plan.py)

### 出力候補の検査実装を改訂する

`preserve_from` で保持された `verify_candidate` の実装や引数のデコードが変わる場合は、候補と同じ検査実装および引数の割当てを含む承認版を `plan_from` に指定する。`revise_requirements` に発行条件のIDを渡すか、`revise_requirements_for` で入口を指定する。要求ノードの文面が同じでも、検査の改訂だけを承認できる。この場合も旧版の保存例、入出力の保護、他の保持条件を検査する。発行担当が承認を管理する環境では、同じ指定を環境ポリシーで固定できる。 [発行時に承認を固定する設定](#発行に使う承認を環境で固定する)

保持した検査について、`review` は検査関数と到達するコード・型、検査へ渡す公開引数のパーサーと選択肢を承認版と比較する。検査関数や引数の消失・変更を報告し、実装の変更は関連する保存例にも結び付ける。`preservation.output_verifier_revision` は基準版・候補版の要求 ID、候補の検査関数 ID、承認状態 `approved` を示す。承認の選択がない場合は `deliver` が `release_preservation_needs_review` と `stage:"plan"` を返し、計画にある検査が候補と異なる場合は `unapproved_output_verifier` を返す。比較は SPG の構造に基づくため、挙動を維持した改訂でも承認の対象になる。 [実行時の候補検査](FILE_IO.md#検査してから候補を発行する)

候補版の旧実行例には、発行予定の実行ファイルを使う。引数、事前ファイル、期待する終了コード・出力ファイルが現在の試験と同じ場合は、同じ発行操作で得た合格を再利用する。旧条件が異なる場合は、この実行ファイルを旧条件で実行する。基準版は、基準コミットのアーカイブと実行ファイルで確認する。 [版を区別した検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_archive.py)

動的ライブラリを発行する場合も、候補版の C 例は発行予定のライブラリをロードして実行する。旧例は公開名とシグネチャが対応する候補の入口で確認する。要求 ID、入口、引数、戻り値と出力バッファの期待値が一致する場合は、同じ発行操作の合格を再利用する。旧条件が異なる場合は、発行予定のライブラリでその条件を検査する。基準版は基準コミットのアーカイブとライブラリで確認する。新旧条件の照合後に、同じファイルを指定パスで利用できるようにする。 [C の例を指定する方法](VERIFICATION.md#公開関数の戻り値を保存する)・[発行ファイルと観測の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/native/test_native_archive.py)

編集を含むときは SPG の保存後に成果物を発行する。確定直後に他のプロセスが出力名を取得した場合などは、確定したリビジョンと `artifact.status: "failed"`、`artifact.diagnostics` が返る。応答を受け取る前にセッションが切れた場合は、再接続して `overview` のリビジョンと出力先を確認する。

発行担当が旧ライブラリの検証結果を承認している場合は、その完全な Git ID を `preserve_from` に、記録ファイル名を `baseline_evidence` に渡せる。旧結果を参照し、今回発行するライブラリの条件は実行して確認する。 [承認した旧観測を発行に使う](DELIVERY.md#承認済みの旧実行結果を引き継ぐ)

発行を再試行する際は、確定したリビジョンと同じ承認条件、新しい出力名を `deliver` に渡し、`edits:[]` を指定する。保存済みのリビジョンと SPG を維持し、発行候補そのものを最初から検証する。開発と発行を別工程にする場合も同じ操作を使える。発行担当が提出版のリビジョンを指定し、信頼する設定から旧版と計画の承認 ID を渡す。 `build` は確定版から開発用の成果物を生成し、`status:"built"` を返す。保存した動作例が失敗する版でも、コンパイルに成功すれば生成できる。引き渡す工程では `deliver` の `artifact.status:"published"` を確認し、`artifact.sha256` を受け渡したファイルと照合できる。 [別工程での LZ4 の発行](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/LZ4_COMPATIBILITY.md#提出された版を変更せずに発行する)

`apply` と `deliver` に `"receipt":"summary"` を指定すると、確定後の応答には `verified_requirements_count` で合格した実行条件の件数を返す。`deliver` の構造差分は `change_counts` に追加・削除・更新の件数と入口の変更の有無を返す。発行結果、リビジョン、挿入 ID、操作の結果、旧契約と計画条件の判定は合わせて確認できる。条件や差分の ID が必要な操作では `"receipt":"full"` を使うか、この指定を省略する。失敗例の要約は `"diagnostics":"summary"` で指定する。 [診断の内容](VERIFICATION.md#確定直前に現在の合格版から回帰を修復する)

## 承認と実行条件

### 発行に使う承認を環境で固定する

発行専用のプロセスで `MIZUME_RELEASE_POLICY` に JSON ファイルのパスを指定する。設定は `format:1`、`artifact`（`executable`、`dylib`、`static_archive`）と、承認条件またはファイル畳み込みの資源上限を少なくとも一つ持つ。承認条件は `preserve_from`、`plan_from`、`native_probe`、空でない `native_headers`。旧版と計画の承認は完全な Git コミット ID で指定する。同じファイルに `baseline_evidence`、`allow_toolchain_change`、`revise_requirements` または `revise_requirements_for` も設定できる。ファイルは16 KiBまで。

`deliver` が承認や成果物の種別を省略したときは設定から補う。指定した値が設定と異なると `release_policy_conflict` を返す。承認した改訂が設定に含まれる場合、同じ改訂だけを実施できる。応答には適用したファイルの `release_policy_sha256` が入る。通常発行・事前検証・候補選択は、検証を終え、SPG を確定する前に同じ設定ファイルのハッシュを照合する。異なれば `release_policy_changed` を返して確定と発行を中止する。正式発行と保持していた候補の発行では、成果物の SHA-256 を照合した後、出力を配置する直前にも確認する。その時点で設定が変わっていれば、確定済みの SPG を保持し、`artifact.status:"failed"` と `release_policy_changed` を返す。開始時に設定ファイルの読込み・構文・承認指定が失敗した場合は `invalid_release_policy` を返す。

[固定承認を使った検証](https://github.com/rvo-jp/Mizume/blob/82bfa8f60fb7c03767a3d36a8f622ee25c230f87/docs/research/RESEARCH.md#承認条件と検証済み候補の引き継ぎ)

#### 配布先に合わせて畳み込みのバッファ上限を固定する

実行ファイルの `deliver` に `max_fold_buffer_bytes`（1〜8,388,608）を追加すると、その成果物で到達する各 `fold_file` と `fold_line_pair` の上限は、ノード上の `max_buffer_bytes` と指定値の小さい方になる。発行担当は同じ値を `MIZUME_RELEASE_POLICY` に指定できる。既存の SPG から配布先ごとに異なる上限で発行でき、`edits:[]` ならリビジョンは進まない。

```json
{"format":1,"artifact":"executable","max_fold_buffer_bytes":32768}
```

応答の `max_fold_buffer_bytes` は発行に使った上限。発行環境で固定した場合は、事前検証の SHA-256 が設定と成果物に結び付く。上限を変更したときは再度事前検証する。保存条件と必要な旧版の観測は、上限を適用した同じ候補で検査する。対象は `fold_file` と `fold_line_pair` の入力バッファ。 [ネイティブ実測](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FILE_FOLD_SCHEDULE.md#配布先の上限で同じ確定版を発行する)

#### 証明できたファイル更新の参照表を生成する

実行ファイルの `deliver` または発行設定に `fold_lookup_budget_bytes` を指定する。生成した表を LLVM へ渡す際の合計バイト数の上限で、入力バッファ用の上限とは独立する。未指定、または表一枚分の1,028バイト未満の場合は元の更新を使う。

```json
{"format":1,"artifact":"executable","max_fold_buffer_bytes":32768,"fold_lookup_budget_bytes":1028}
```

`fold_file` の更新式に `(i32, i32) → i32` の関数呼び出しがあり、その第二引数に現在のバイトを直接渡す場合、Kernel が元の更新を観測して表を作る。すべての初期状態と0〜255のバイトについて Z3 で同値と確認できた呼び出しだけを差し替える。同じ更新が複数の対象呼び出しに使われる場合は一枚の表を共有する。通常の呼び出しは元の関数を使い、SPG は変わらない。

応答の `fold_lookup` に予算、使用した表のバイト数、証明できた更新数、置き換えた呼び出し数を返す。同値性が成立しない、証明が不明、ソルバーが利用できないなどの場合は元の更新を使い、`skipped` に理由ごとの件数を返す。発行時の保存例と必要な旧版の観測は、選んだ方式を含む同じ候補で検査する。発行設定に固定した場合は、表の有無を含む成果物と設定を事前検証のハッシュで照合する。 [導出と計測](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FILE_FOLD_SCHEDULE.md#元の更新関数から別の更新を導出する)

#### 証明できたファイル更新を並列処理する

実行ファイルの `deliver` または発行設定に `fold_parallel_lanes`（1〜4）を指定する。これは呼び出し元を含め、一つの畳み込みで同時に処理できる区間数の上限。未指定または1ならワーカーを追加しない。1〜4を指定した場合、短いバイト履歴から妥当性と観測値が決まると証明できる更新は、同じ走査の中で複数バイトをまとめて処理できる。2以上で、状態とバイトをこの順に直接渡す `(i32, i32) → i32` の更新を対象に、元の順序で合成できる規則を導く。`i32` のレコードは、各フィールドの独立した更新を証明できる場合か、状態全体とバイトを受け取る関数がレコード全体の剰余アフィン変換だと証明できる場合に扱う。`bool` が1〜2個あり、ほかのフィールドが `i32` のレコードでは、真偽値の遷移と各計数値の増分が現在の計数値に依存しないことを証明できる場合に扱う。表の生成も指定した場合は証明済みの表を併用できる。 [結合規則の証明](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FILE_FOLD_SCHEDULE.md#更新式だけから区間の結合を導く)

初期値がリテラルのレコードでは、従来の結合を使えない場合にも、有限の制御状態と各整数の更新を SPG から調べる。本体が空でリテラルのレコードを直接返す初期化関数も扱う。次の整数を元の整数一つと定数の加算、または定数で表せるとき、入力の順に合成する区間要約を生成する。制御状態に含められるのは真偽値と、到達する値を有限に閉じられる整数一つ。この解析は外部ソルバーを使わず、到達状態、分類したバイト、生成する表の大きさを制限する。 [位置を引き継ぐファイル走査](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FILE_FOLD_SCHEDULE.md#状態の位置を引き継ぐ並列走査)

```json
{"format":1,"artifact":"executable","max_fold_buffer_bytes":1048576,"fold_lookup_budget_bytes":1028,"fold_parallel_lanes":4}
```

実行時は一度の読み取りで保持した区間を共有する。256 KiB 以上の区間が二つ取れる場合だけ並列処理し、スレッドを開始できない区間は呼び出し元が処理する。条件に合わない更新、結合の証明が得られない場合、小さい入力バッファでは順次処理を使う。入力バッファの上限と読み取ったバイト数の計上はそのまま適用する。スレッドや結合用の補助領域は入力バッファとは別に使う。

応答の `fold_parallel` に `max_lanes`、加算の `additive_folds`、ビット線形の `linear_folds`、該当する場合はスカラーの剰余アフィン変換を使う `affine_folds` を返す。レコードは独立した複数の結合を使う `record_folds`、全体を一つのアフィン変換として結合する `coupled_folds`、真偽値の状態を引き継ぐ `finite_folds` に数える。そのうち先頭1バイトで状態が一致し、後続の計算を共有できる畳み込みは `reset_mode_folds` にも数える。元の整数を選んで引き継ぐ結合は `copy_folds` に数える。そのうち短い履歴からの走査を生成できた件数は `local_scans` に返す。適用できない畳み込みについては `skipped` に理由と件数を返す。結合規則が使えることを示す情報で、実際の入力でスレッドが稼働した数は実行時に決まる。発行設定で固定すると、同じ候補で保存例と必要な旧版の観測を検査し、成果物と設定を事前検証のハッシュで照合する。

#### 承認した依存とヘッダー一式を固定する

発行担当は `native_headers` に、対象ターゲット用のアーカイブと、それに対応するヘッダー一式を固定できる。

```json
{"format":1,"artifact":"dylib","native_headers":[{"archive":12,
  "sha256":"0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
  "commit":"0123456789abcdef0123456789abcdef01234567",
  "header":"include/dependency.h","files":["include/dependency.h","include/types.h"]}]}
```

承認は16件まで。各項目は `native_archive` の ID、現在のネイティブターゲットで許可する SHA-256、完全な Git コミット ID、入口の `.h`、入口を含む1〜64件の付随ファイルを指定する。依存の同じ ID に複数のハッシュを承認できる。候補が固定するハッシュに対応するヘッダーと戻り値の条件を使う。同じ ID とハッシュの組は1件に限る。パスは SPG のディレクトリからの相対パス。指定コミットの通常ファイルを、各依存につき合計8 MiBまで、同じ相対配置で一時ディレクトリに復元する。Clang にはその配置とホストの標準ヘッダーを使い、`CPATH` と `C_INCLUDE_PATH` による追加探索を外す。

設定がある場合、候補のすべての C インポートと C 資源は承認した共有依存を参照する。未承認の参照は `unapproved_native_import`、対象ターゲットのハッシュが承認と異なれば `unapproved_native_archive`、Git に承認ファイルがなければ `invalid_native_header_approval` となる。Kernel は発行する候補の C 宣言をビルド前に照合し、確定済みの提出を `edits:[]` で発行する場合も同じ条件を適用する。成功応答の `native_headers` に、検査した依存 ID `archive` と `checked_import_symbols` が入る。アーカイブとヘッダーの組み合わせの承認は発行担当が行い、発行時に実際のアーカイブと保存した振る舞いも検査する。 [共同で使う二つのヘッダーを固定した発行](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/ZSTD_RESOURCES.md#承認した依存を確定後の発行に適用する)

#### 公開入口が返す外部 API の結果を指定する

共有ライブラリを発行する場合、`native_headers` の各依存に `"return_from":[{"export":"decode_counts","import":"uncompress2_z"}]` を指定できる。公開 C シンボルと外部 C インポートのシンボルを名前で指定する。各依存につき32件まで。公開シンボルは承認全体で一意とする。候補の公開入口が正常に返る場合、その値が指定した承認済みアーカイブのインポートに由来することをコンパイル前に検査する。共有ライブラリ向けの規則を実行ファイルの発行に指定した場合は `invalid_release_policy` となる。

Kernel は関数の戻り式を辿り、内部関数への呼び出し、レコードのフィールド取得、ローカル変数を経由できる。同じブロックの直列の初期化・代入は実行順に追跡する。分岐やループで書き換わり得る変数の出所は未確認に戻し、その後の無条件の代入から追跡を再開する。指定した公開入口が見つからなければ `missing_approved_c_export`、結果の出所を確認できなければ `unproven_native_export_result` を返す。他の入口での呼び出しや、後で上書きされた値だけでは条件を満たさない。成功時は `native_headers` の各項目に `checked_export_results` が入る。引数や出力バイトが正しいことは、保存した要求とネイティブ試験で確認する。 [zlib の発行試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/ZLIB_COUNTS.md#新版-api-の利用を公開入口ごとに保持する)

#### 既存のネイティブ試験を発行条件にする

信頼する発行環境の設定に `native_probe:{"executable":"/absolute/path/to/check","sha256":"…"}` を加えると、`deliver` は保存条件と互換条件を満たした候補を、承認した検査用実行ファイルへ渡す。検査用実行ファイルは、第一引数で候補の絶対パスを受け取り、合格時に終了コード0を返す。候補と検査用実行ファイルは一時領域にコピーする。検査用実行ファイルは、コピー後の位置でも起動できるように用意する。

承認ファイルと実行ファイルを発行担当が管理する。検査の開始前に承認したハッシュを照合し、終了コードまたは期限で不合格となった場合は、確定版と発行先を保持する。候補のコピーを検査が変更した場合も確定を拒否する。試験の期限は `MIZUME_NATIVE_TIMEOUT_MS` を使い、既定は2秒。macOS と Linux では期限を超えた検査のプロセスグループを停止する。発行に成功すると、`native_probe` に検査用実行ファイルと実際に発行した成果物の SHA-256 を返す。 [結果とファイルの検査](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_probe.py)

`native_probe` に `metrics:true` を指定すると、第2引数に計測値の出力ファイルのパスを渡す。`{"runtime_ratio":1.2,"maximum_ratio":3}` のように、名前と有限の数値の組を1〜16件、4 KiB以内の JSON で書く。名前は1〜48文字の ASCII 英数字とアンダースコア。成功時は `native_probe.metrics`、有効な計測値を伴う不合格時は `release_probe_metrics` で返す。終了状態と設定した観測条件を確認する。正常終了時に有効な計測値がない場合は `invalid_release_probe_metrics` で止まる。 [計測値と実行ログの試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_probe_metrics.py)

#### C 資源を使う公開入口にネイティブ検査を適用する

共有ライブラリの発行方針で `preserve_from` を指定し、`native_probe` に `"c_exports_using":{"resource":17,"abi_from":24}` を加えられる。 `resource` は承認版の `c_resource`、`abi_from` はその資源を使う承認版の C 公開入口の ID。検査用実行ファイルには候補ライブラリに続いて、検査する C シンボルを一行に一つずつ列挙したファイルの絶対パスが渡る。 `metrics:true` のときは、従来どおり第2引数が計測値の出力先となり、シンボル一覧は第3引数になる。

Kernel は確定候補の構造依存と関数呼び出しをたどり、直接または間接に資源を使う公開入口を選ぶ。承認版で同じ資源を使っていた入口も含めるので、候補から資源への参照を削除しても対象に残る。資源のタグ、取得と解放のシンボル、アーカイブへの結び付けは承認版と一致させる。対象の入口が欠ける場合や、引数・戻り値・公開引数の配置が承認した ABI と一致しない場合は、候補をコンパイルする前に `invalid_release_probe_coverage` で発行を止める。

成功時は `native_probe.checked_c_exports` に検査へ渡したシンボルを返す。発行担当は、対象の入口に共通の振る舞いを確認する検査用実行ファイルを承認する。どの入口で回復や永続化が成功したかは検査用実行ファイルで確認する。構造依存の探索は SPG に現れる範囲を対象とする。外部コードが独自に開始する処理や、共通の検査では扱えない公開 ABI は、発行時に別途確認が必要になる。 [SQLite での検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/C_HEADER_BINDINGS.md#資源を使う新しい公開入口にも保存結果の検査を適用する)

資源を介さない C 呼び出しから入口を選ぶ場合は `"c_exports_using":{"import":17,"abi_from":24}` を使う。 `import` は承認版の `c_import` の ID で、候補でも同じ宣言を参照する。共有依存のアーカイブのハッシュは既存の規則に従って更新できる。

公開するモジュール全体を選ぶ場合は `"c_exports_using":{"module":17,"abi_from":24}` を使う。承認版と候補の両方で、指定モジュールの関数を公開する C 入口を列挙する。新しい入口が以前の外部依存を使わない場合でも検査に含む。承認版の入口と ABI を維持し、同じ観測器で呼び出せる公開 ABI を使う。別のモジュールの入口には、その公開境界に合った発行条件を設定する。選択には `resource`、`import`、`module` のいずれか一つを指定する。 [SQLx の発行試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SQLX_STREAM_TERMINATION.md#モジュールの新しい公開入口を検査に加える)

#### 共通の結果列から公開 API の検査を導出する

`native_probe.events` に、処理をすべて観測した場合の期待値 `cases` と、各公開 API で見える結果を表す `views` を設定できる。たとえば、行を一つ返したあとで失敗する処理を次のように指定する。

```json
{
  "cases": {
    "conflict": [
      {"kind": "value", "channel": "row", "value": 7},
      {"kind": "error", "code": "conflict"},
      {"kind": "end"}
    ]
  },
  "views": {
    "fetch_rows": {"mode": "stream", "channel": "row"},
    "fetch_all": {"mode": "collect", "channel": "row"},
    "fetch_first": {"mode": "first", "channel": "row"}
  }
}
```

`value` は符号付き64ビット整数。ケース、ビュー、値のチャネル、エラーコードの名前は1〜48文字の ASCII 英数字とアンダースコアを使う。ケースとビューは一つ以上必要。承認する結果列は `end` で一度終了し、`error` がある場合はその直後に終了する。

| モード | 選んだチャネルから期待する結果 |
| --- | --- |
| `stream` | 対象の値、エラー、終了を元の順番で返す |
| `collect` | 成功時は対象の値の列を返す。失敗時はエラーを一つ返す |
| `first` | 対象の最初の値か、それより前のエラーを一つ返す。どちらも無い場合は空の列を返す |

`channel` を省略するとすべての値が対象になる。上の例では、`fetch_rows` は値・エラー・終了、`fetch_all` はエラー、`fetch_first` は値を観測する。

検査用実行ファイルへ入力を渡す場合、各ケースを `{"input":{"needle":7,"strict":true},"trace":[{"kind":"end"}]}` の形にする。`input` は名前から符号付き64ビット整数、真偽値、文字列への対応。キーにはケース名と同じ規則を使う。同じ契約の全ケースをこの形式にそろえる。結果列だけを指定する既存の形式も使える。

入力付きの契約では、Kernel がケース名と `input` の対応だけを一時 JSON ファイルに書き、その絶対パスを検査の最後の引数として渡す。検査用実行ファイルはこの入力を候補に適用して観測を返す。期待値の照合は Kernel が行い、終了後に入力ファイルの内容や種類が変わっていれば `release_probe_inputs_changed` で止める。

承認済みの検査用実行ファイルには、従来の引数に続けて観測ファイルの絶対パスが渡る。候補を観測し、ビュー名からケース名、その観測結果の配列へ対応する JSON を書く。上の例では、`{"fetch_rows":{"conflict":[…]},"fetch_all":{"conflict":[…]},"fetch_first":{"conflict":[…]}}` の形になる。全ビューと全ケースを含め、観測ファイルは通常512 KiB以内とする。Kernel が期待値を導出して観測と照合し、合格時は `native_probe.checked_event_cases` に検査した組数を返す。不一致の場合は `release_probe_event_mismatch` が、最初の差を `release_probe_events` の `view`、`case`、0始まりの `index`、`expected`、`actual` で返す。結果がその位置まで無い場合は `null`。観測が欠けるか形式が不正なら `invalid_release_probe_events` となる。

入力付きのケースでは、`state:{"after_all":[1,3,4],"after_first":[1,3]}` のように、実行後の状態を名前付きの整数列で登録できる。状態を検査するビューの `state` にグループ名を指定し、全ケースにそのグループを用意する。観測器はそのビューの各ケースを `{"trace":[…],"state":[1,3,4]}` で報告する。引数の入力ファイルに期待する状態は含まれない。Kernel は結果列を投影して照合し、状態列も順序と値を照合する。状態が不一致なら `release_probe_event_mismatch` の `release_probe_events` に状態グループ名 `state` と、異なる位置の整数または `null` を返す。要求された状態の観測自体が欠けていれば `invalid_release_probe_events` となる。`state` を指定しないビューは結果列を照合する。観測器が同じ報告に状態も含めることはできる。 [SQLx の保存行の検査](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SQLX_STREAM_TERMINATION.md#入力と保存結果を一緒に引き継ぐ)

ビューの対応付けと、候補から結果を測る手順は発行担当が承認する。Kernel が導出するのは指定したケースとビューでの期待値。全入力や、外部状態の変化を検査する場合は、それに対応する観測も用意する。 [SQLx を含む発行試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SQLX_STREAM_TERMINATION.md#共通の結果列を発行条件として使う)

`events.follow_exports:true` を指定すると、`views` のキーは `c_exports_using` が選ぶ C シンボルに対応する。Kernel は、選ばれた全入口に発行前の検査を要求する。登録済みの入口と同じ関数を公開する別名や、引数を同じ順番で渡し結果をそのまま返す関数は、同じ C 結果の対応付けを持ち、適用できる承認済みビューが一意なら、そのビューを引き継ぐ。間に純粋な局所の別名や委譲関数があっても追跡する。 新しい入口で製品の振る舞いを変える場合は、発行担当が `views` または `set_views` でその契約を先に指定する。構造上の同じ委譲関係では、変更後に求める振る舞いまで判断できない。 [cJSON の事例](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/CJSON_SORT_POLICY.md#追加時と後続の発行で検査する)

継承先が決まらない場合は、コンパイル前に `missing_release_probe_view` が対象の入口を示す。候補側での依存の削除と、承認済みの入口を削除せずに別実装へ差し替える変更でも、承認版で選んだ入口は検査に残る。検査用実行ファイルは、第1引数の候補と `c-exports.txt` にある全シンボルを使って観測を作る。新しい入口に合わせた観測用実行ファイルの再ビルドは、同じ ABI を名前で処理できる場合に省ける。成功時の `native_probe.inherited_event_views` は、新しいシンボルと引き継いだ既存ビューを返す。資源・インポートを指定した場合は、現在か承認版のどちらかでその依存へ到達する入口を選ぶ。モジュールを指定した場合は、その所属から検査対象を選ぶ。選択内の新しい公開入口に継承先が無ければ、明示したビューで検査する。 [SQLx の公開入口追加の試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SQLX_STREAM_TERMINATION.md#公開入口の追加に検査を引き継ぐ)

#### 発行時に既存の結果列とビューを維持する

発行担当が、承認版の SPG と同じディレクトリに16 KiB以内の JSON を Git で保存する。内容は承認済みの `{"events":{…},"c_exports_using":{…}}`。ここでの `events` はビュー、明示ケース、使用する場合は生成結果のハッシュを含む完全な定義で、入口の選択を使わない契約では `c_exports_using` を省ける。後続の発行方針では同じコミットの `preserve_from` を指定し、`native_probe.events` に `{"baseline":{"file":"approved-events.json"}}` を設定すると、そのコミットに保存したケース・ビューと `follow_exports` の設定を使う。発行方針の `c_exports_using` は承認版の指定と同じにする。

新しいケースは `events.add_cases`、追加・変更する明示ビューは `events.set_views` に該当分だけ設定する。`add_cases` で承認済みのケース名を再利用すると、値が同じでも拒否する。継承元が変わる場合も、既存ビューの意味を変えるには `baseline.revise_views` に該当する公開入口を記載する。たとえば `{"baseline":{"file":"approved-events.json","revise_views":["fetch_v2"]},"set_views":{"fetch_v2":{"mode":"collect","channel":"row"}}}` で一入口の取得方法を改訂できる。従来の完全な `cases`・`views` と `baseline` を併記する設定も使える。

入力を持つ承認済みケースに状態検査を足すには、`events.add_states` に `{"insert":{"saved":[1,3,4]}}` の形でケース名と追加する状態グループを指定する。追加したグループはビューの `state` で参照し、そのビューが検査する全ケースに用意する。既存グループの値とケースの入力・結果列は承認版からそのまま使う。同じ値でも既存グループは `add_states` で指定できない。宣言済みのビューに追加する場合は `set_views` と `baseline.revise_views` で明示する。指定する改訂範囲には、継承で検査内容が変わる入口も含める。

承認済みの状態だけを変えるには、発行担当が `events.revise_states` にケース名、状態グループ名、新しい値を指定する。たとえば `{"baseline":{"file":"approved-events.json"},"revise_states":{"insert":{"saved":[1,3,4]}}}` で、`insert` の既存の `saved` を改訂する。入力・結果列と、指定外のケース・グループには既存の条件を使う。同じグループを見るすべてのビューに改訂を適用し、継承ビューも候補で実行する。改訂には、旧版に存在して検査されていたグループ、変更された値、新版でもそのグループを検査するビューが必要。ビュー自体の変更は従来どおり `baseline.revise_views` で承認する。合格時の `native_probe.revised_event_states` は改訂したケース名からグループ名の配列への対応。 [fmt の二段階の改訂](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FMT_STATE_REVISIONS.md)

既存ケースの入力・結果列を維持し、状態とビューには承認済みの改訂を適用する。追加ケースも承認版と同じ入力形式にそろえる。ビューも追加できる。承認済みの入口の選択条件を維持し、入口の自動選択とビューの継承を有効にしていた場合はその設定も維持する。ビューは継承を解決したうえでモード、チャネル、状態グループを比較する。`revise_views` には両版にある実際の変更だけを名前で列挙する。省略時は改訂を承認しない。指定外の改訂、既存ビューの削除、承認のない期待値の変更、余分な承認名は `release_probe_contract_changed` で拒否する。承認ファイルを読めない場合、内容が不正な場合、入口の選択条件が異なる場合は `invalid_release_probe_baseline` となる。改訂を承認しても候補を実行して全組を検査する。合格時の `native_probe.revised_event_views` に改訂したビュー名が入る。

依存の削除やモジュール間の移動で選択から外れた承認済みの公開入口には、初回の発行でもビューを明記する。明記がなければ `missing_release_probe_view` で拒否する。次の承認版にも明記したビューを保存すると、同じ入口の検査が続く。

発行方針の `native_probe.export_event_contract:true` を指定すると、発行に成功した応答の `native_probe.event_contract` から、次の承認版へ保存する JSON を取得できる。含まれるのは検査に使った条件を保存する `events`、設定している場合の `c_exports_using`、確定した SPG の `graph_sha256`。候補の観測値は期待値へ取り込まない。明示ビューを保存し、継承ビューは次回も SPG から導出する。旧版への参照と今回限りの改訂指定は保存しない。事前検証や不成立の発行では返さない。16 KiBの承認ファイルに収まらなければ `invalid_release_event_contract_export` で発行を止める。

発行担当は `event_contract` を空白を省いた JSON で保存し、対応する SPG と同じ Git コミットで承認する。ハッシュ付きの条件を別のグラフと組み合わせると、次回 `invalid_release_probe_baseline` で拒否する。 [SQLx の改訂試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SQLX_STREAM_TERMINATION.md#一つの入口だけの振る舞いの改訂を承認する)

#### 承認した規則から結果列を生成する

発行環境で `native_probe.case_generator:{"executable":"/absolute/path/to/generator","sha256":"<実行ファイルの SHA-256>"}` を設定し、`events.generated_cases_sha256` に生成結果の SHA-256 を指定できる。新規の契約では `cases` と併用でき、生成したケースだけを使うなら `cases` を省略できる。既存の承認に初めて追加する場合は `events.add_generated_cases_sha256` を `baseline` とともに指定する。実行ファイルと生成結果のハッシュはいずれも64桁の小文字16進数。

発行前に、Kernel は発行環境が指定した生成器を一時領域にコピーしてハッシュを照合し、出力先の絶対パス一つを渡して実行する。生成器には候補成果物のパスを渡さない。生成器は通常の `cases` と同じ形式の JSON オブジェクトを、32 MiB 以内の通常ファイルに書く。出力は空白も含むバイト列のハッシュで照合する。初回承認時は発行担当が同じ生成器で出力を確認してハッシュを記録する。

生成したケースの名前は手書きのケースと重複できない。従来の結果列・入力形式・状態グループの検査を、両方を合わせた集合に適用する。観測器には従来どおり入力だけを渡す。生成ケースを使う契約の観測ファイルの上限は32 MiB。生成結果が承認値と異なる場合は `release_probe_generated_cases_changed`、構造やケースの組み合わせが不正な場合は `invalid_release_probe_generated_cases`。生成器の承認が欠ける場合、実行ファイルのハッシュが異なる場合、実行が正常終了しない場合、出力が所定のファイルでない場合は `invalid_release_probe_case_generator` で発行を止める。

`export_event_contract` の承認ファイルは、明示したケースと生成結果のハッシュを保存する。通常の後続発行では承認済みハッシュを維持し、同じ結果を再生する。既存の `add_cases` と `revise_states` は明示ケースに使える。 [SQLite の発行試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SQLITE_PREPARE_SCOPE.md#承認したケースを生成して引き継ぐ)

生成結果の更新には、新しいハッシュを `events.replace_generated_cases_sha256` に指定し、`native_probe.previous_case_generator` で旧承認の結果を再生する実行ファイルを指定する。旧生成器の形式も `case_generator` と同じ。両生成器のファイルのハッシュと、各生成結果のハッシュを照合して比較する。既存のケース名・入力・結果列を保持したまま、新しい名前のケースを追加できる。

既存ケースの状態を改訂する場合は、`events.baseline.revise_generated_states:{"nan":["padded"]}` のように、変更を承認するケース名と状態グループを指定する。指定した状態は両版で検査され、実際に変更されている必要がある。ケースの削除や入力・結果列の変更、承認外の状態差、余分な改訂指定は `release_probe_contract_changed`。候補は新しい条件の全ケースで検査し、成功時は `revised_event_states` に変更した状態を返す。次の承認ファイルには新しいハッシュを保存する。 [fmt の公開版による比較](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FMT_STATE_REVISIONS.md#生成した条件に同じ改訂を適用する)

#### 旧期待値に規則を適用して改訂を承認する

改訂するケースと新しい状態を旧期待値から導く場合は、`native_probe.revision_generator` に生成器の絶対パスと SHA-256 を指定し、`events.baseline.generated_revision_sha256` にその出力の SHA-256 を指定する。`replace_generated_cases_sha256` と旧・新版のケース生成器を使う更新で利用できる。この方式では `revise_generated_states` のケース名列挙を省く。

Kernel は先に旧ケース生成器の出力を旧承認のハッシュと照合する。改訂の生成器には第1引数で出力先、第2引数でその旧ケースを置いた JSON ファイルの絶対パスを渡す。新しい期待値や候補バイナリのパスは渡さない。改訂の出力は `{"case":{"state_group":[1,2]}}` の形式で、32 MiB 以内の通常ファイル。事前承認した出力とバイト単位で照合する。

Kernel は旧・新版で観測される変更済みの状態に限って、改訂の出力と新版の期待値が一致することを要求する。ここで指定された範囲以外では以前の入力・結果列・状態を維持する。成功時の `native_probe.generated_revised_states_count` は承認して照合したケースと状態グループの組数。指定した全ケースの実行検査も行い、次の承認には新版のケース生成結果のハッシュを保持する。 [fmt の広域発行試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FMT_STATE_REVISIONS.md#広域試験を発行条件にする)

#### 分割を変更できる連続範囲を検査する

発行方針に `preserve_from` と `native_probe.partitions_from:"wav-contract.json"` を指定する。承認版の SPG と同じディレクトリに、次の形式の JSON を Git で登録する。Kernel は承認コミットのファイルを読み、現在の発行方針はファイル名だけを指定する。承認ファイルの上限は16 KiB。

```json
{
  "format": 1,
  "views": ["frame", "packet"],
  "cases": {"wav": {"start": 0, "end": 5001, "ticks_per_second": 48000}}
}
```

ビューとケースの名前は1〜48文字の ASCII 英数字かアンダースコアで、各集合に一つ以上の異なる名前を指定する。ケースごとに符号付き64ビット整数の半開区間 `[start, end)` と、正の符号なし32ビット整数の `ticks_per_second` を指定する。同じケースをすべてのビューで検査する。

計測値、C シンボル一覧、結果列を使う場合は、その後の最後の引数で観測出力先を渡す。検査用実行ファイルは、`{"frame":{"wav":[…]},"packet":{"wav":[…]}}` の形で、全ビューの全ケースを512 KiB以内の JSON に書く。各配列要素は `{"start":0,"ticks":4096,"microseconds":85333}` の形。`start` は符号付き64ビット整数、`ticks` は正の符号なし64ビット整数、`microseconds` は符号なし64ビット整数。

観測順の隣り合う区間に隙間や重複がなく、承認した範囲を覆うことを検査する。空区間には空の配列が対応する。各区間の秒数はティック数と承認した単位から求め、整数マイクロ秒への丸めで生じる半マイクロ秒までの差を許す。区間の件数や切れ目は変えられる。

不一致は `release_probe_partition_mismatch` が `release_probe_partitions` にビュー、ケース、0始まりの位置、理由、次に期待した開始位置、承認済みの終点と単位、該当する観測を返す。理由には `discontinuity`（隙間または重複）、`past_end`（範囲外）、`duration`（秒数の不一致）、`incomplete`（末尾までの観測が不足）がある。観測が欠ける場合、その位置の `actual` は `null`。承認コミットの指定漏れやディレクトリを含むパスは `invalid_release_policy`。不正な承認ファイルと観測ファイルは、それぞれ `invalid_release_probe_partition_contract`、`invalid_release_probe_partitions` で止める。成功時は `native_probe.partitions` に検査組数 `checked_cases` と承認ファイルの `contract_sha256` を返す。 [FFmpeg の発行検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FFPROBE_DURATION.md#一つの承認条件を後続の発行に適用する)

元の JSON レコードを渡す場合は、承認ファイルに `record_projection` を加える。

```json
{
  "records": "packets_and_frames",
  "view": "type",
  "equals": {"stream_index": 0},
  "fields": {
    "frame": {
      "start": ["pts"],
      "ticks": ["duration", "pkt_duration"],
      "seconds": ["duration_time", "pkt_duration_time"]
    },
    "packet": {
      "start": ["pts"],
      "ticks": ["duration"],
      "seconds": ["duration_time"]
    }
  }
}
```

観測器は `{"wav":{"packets_and_frames":[…]}}` のように、承認済みのケース名から JSON オブジェクトへの対応を書き出す。Kernel は `records` の配列だけを読み、各レコードの `view` で承認済みのビューを選ぶ。任意の `equals` はレコード内の指定フィールドを符号付き64ビット整数と照合する。`fields` は承認済みビューすべてに対応し、各役割に一つ以上の名前を指定する。指定する名前は1〜48文字の ASCII 英数字かアンダースコア。レコード内で参照する名前は、ビューごとに異なる役割で共有できない。

`start` と `ticks` は元の JSON 整数を使う。`seconds` は非負の十進秒の文字列で、小数部は付ける場合に1〜6桁。整数マイクロ秒に正確に変換する。各役割で承認した名前のいずれかが必要で、同時に現れた別名は変換後の値がすべて一致する必要がある。ケース名、各ケースの最上位オブジェクト、選択したレコードのキーの重複や、承認外のビュー、別名の不一致は `invalid_release_probe_partitions` で発行を止める。選択に使わない属性は照合の対象外。 [公開名をビューごとに承認する試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FFPROBE_DURATION.md#観測器から公開名への依存を取り除く)

#### 承認済みの例を異なる順番で実行する

発行環境を `{"format":1,"artifact":"dylib","preserve_from":"<承認済み Git コミットの完全 ID>","history_independent":[42]}` と設定すると、`deliver` は指定した C 公開入口の結果が直前の呼び出しから独立しているかを検査する。`history_independent` には承認版の C 公開入口 ID を最大8件指定できる。候補側も同じ ID、C シンボル、ABI を持つ必要がある。各入口に直接付いた、置換実行指定のない保持例を使う。入口ごとに異なる入力が2件以上必要で、全入口の順序付きペアは合計128件まで。上限を超えると `history_pair_limit`、入力が不足すると `insufficient_history_examples` となる。

同じ入口の入力を全順序で二つずつ組み合わせる。同じ入力の連続呼び出しも含める。各ペアの二つは同じプロセスで、ペアごとに新しいプロセスで実行する。どちらの結果も承認版の期待値と照合し、出力バッファの期待も検査する。入力が同じ保持例は一回の呼び出しにまとめ、各保持例の期待値を検査する。成功応答の `history_independent` は入口 `export`、入力数 `inputs`、実行した `pairs` を返す。失敗時の `native_history_failed` は `history_pair` に承認版の二つの保持例 ID を返す。通常の単発検査も実行する。

この設定は呼び出しごとの結果が独立する公開入口向け。指定した例の長さ2の系列を検査する。複数の入口をまたぐ状態共有や、状態を段階的に引き継ぐ処理には、別途対応する系列の検査が必要になる。 [TurboJPEG の発行試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/TURBOJPEG_MODE_STATE.md#承認した例を並べ替えて回帰を拒否する)

## 候補の比較と互換性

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

ホストが `native_probe.retain_preflight:true` を指定すると、事前検証の外部プローブの結果も保持する。承認ではプローブを再実行せず、検査時と同じバイナリを発行する。この設定は、検査時点の観測を承認する場合に使う。発行直前の環境や外部システムを確かめる試験では通常の再検証を使う。事前検証の応答には確認結果を返し、次版で承認に使う `native_probe.event_contract` は発行成功時に返す。[外部プローブの発行試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_probe_events.py)

[検証済み候補を引き継ぐ比較結果と再現手順](https://github.com/rvo-jp/Mizume/blob/82bfa8f60fb7c03767a3d36a8f622ee25c230f87/docs/research/RESEARCH.md#承認条件と検証済み候補の引き継ぎ)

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

### 承認した戻り値の互換性を発行条件にする

対応する純粋な計算を両版からビットベクトル式へ変換し、関数定義と公開入出力の対応が同じ式になる場合は、その場で全入力の同値性を確定する。式が異なるときは通常のソルバー検証を行う。レコードの配置と論理フィールドの対応も双方で確認する。対応外の処理や変換上限に達した場合は引き続き未確認となる。 [初回検証の比較](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SCALAR_COMPATIBILITY.md#両版で同じ式を生成する場合の初回検証)

公開 SPG 関数の戻り値を全入力で維持する方針は、保持要求に `preserve_result_from` を加えて保存できる。戻り値全体を対象とする場合は、承認したローカル Git コミットの完全な ID を文字列で指定する。同じパスの SPG を読み、両版の同じ公開関数を対応付ける。`targets` には、`i32`、`bool`、`size` またはそれらのフィールドを持つレコードを入出力に使う公開関数一つか、モジュール一つを指定する。モジュールを指定すると、承認した版でそのモジュールが公開していたすべての関数を照合する。公開関数が一つ以上必要で、承認した関数が引き続き同じモジュールから公開されていなければ判断不能とする。承認後に追加した公開関数は、次に基準を承認するまで対象に入らない。解析範囲は `review` と共通。 [全入力比較の条件](VERIFICATION.md#変更範囲と検証状況を確認する)

```json
{"kind":"requirement","retained":true,"statement":"承認した版と同じ添字を返す","targets":[52],"preserve_result_from":"0123456789abcdef0123456789abcdef01234567"}
```

公開関数がレコードを返す場合は、比較するフィールドの安定 ID を指定できる。たとえば項目61の既存の値を全入力で維持したまま、同じレコードの別の項目を意図的に改訂できる。この条件は一つの公開関数と、その戻り値に属する一つのフィールドを対象にする。判定と反例に `field` が入り、反例ではその項目の値を両版のネイティブ関数で照合する。既存のスカラー・レコードの純粋な計算、および一つの `byte_view` を使う有限の走査を検査できる。走査の場合は `i32` と `bool` の項目を正確に導ける範囲で判定する。

```json
{"kind":"requirement","retained":true,"statement":"同じ入力を受理する","targets":[52],"preserve_result_from":{"commit":"0123456789abcdef0123456789abcdef01234567","field":61}}
```

`verify` は `result_equivalence` に要求 ID、比較先、判定を返す。モジュールを指定した条件では、モジュールと比較した関数の ID も返す。`summary:true` の場合は `result_equivalence_summary` に関数ごとの同値、相違、判断不能の件数と、同値以外の先頭 4 件を返す。基準版のモジュールから対象を取得できない場合は、条件について一件の判断不能を返す。CI では `verify` の `strict:true` を使うと、保存例の失敗、同値性の不合格・判断不能、未確定の構造条件をエラーとして返す。少なくとも一件の保存例または保持した同値性が必要になる。`apply` の `verify:true` と `deliver` は条件を再実行し、相違や判断不能があれば確定を拒否する。モジュールを照合中に見つけた最初の拒否理由で打ち切る。成功時の `verified_result_equivalence` は条件の ID。`receipt:"summary"` では `verified_result_equivalence_count` を返す。発行ではこの条件に加え、成果物の種類に対応するネイティブ試験にも合格する必要がある。

`deliver` は確定済みの作業版にあるこの条件を、同じ発行操作で外したり、別の参照やフィールドへ付け替えたりする編集を拒否する。承認済みの過去の発行版の条件も守るには、完全なそのコミットを `preserve_from` に指定する。意図した仕様改訂では、変更後の要求を含む `plan_from` と [改訂対象の指定](#通常の発行と再試行)を使う。比較対象として指定した関数またはモジュールと条件の種類を保ち、新しく承認した参照に候補が合うことを確認して発行する。モジュールの基準を改訂すると、新たに承認した版の公開範囲を使う。

両版の公開関数が `(状態型, byte_view) -> 状態型` で、初期値から状態を更新しながら入力を先頭から1バイトずつ読み、最後の状態を返す場合も `preserve_result_from` の対象にできる。Kernel は両版の走査と状態更新の構造を確認する。状態型には `i32`、`bool`、`size`、対応するレコードを使える。状態更新は同じ型の状態と1バイトを表す `i32` を受け取り、同じ型を返す純粋な関数。すべての状態と0から255までの値の一致を検証する。一致すれば任意長の入力で同じ結果になる。更新の差は1バイトの反例として両版で実行する。走査でバッファーを変更する処理や、対象外の更新を含む場合は確定できない。 [CRC32C での全長の検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SCALAR_COMPATIBILITY.md#crc32c-のバイト走査を全長で比較する)

状態に続いて複数の `byte_view` を受け取り、一つの走査の結果を次の入力の走査へ渡す公開関数にも使える。引数は状態を含め16個までで、各ビューを最大一度走査する形が対象。途中の結果に名前を付けることもできる。走査の順序が同じ版では順に全長の一致を検査する。省略または順序変更があれば、1バイトを含むビューを使って反例の有無を調べ、反例がなければ未確認を返す。 [分割した入力の検査](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SCALAR_COMPATIBILITY.md#別々のビューを走査する公開入口を守る)

公開関数がリテラルで初期化したレコードを `byte_view` の1バイトずつで更新する形でも使える。結果には、走査後のレコード、そのフィールド、または走査後のレコードを引数とする純粋な関数を指定する。その関数は `i32`、`bool`、またはそれらのフィールドからなる公開レコードを返せる。初期値と走査を共有関数に置き、`implement_delegation` で公開関数を作っても検査できる。委譲先は SPG のモジュールから公開する。C API への公開は別に指定できる。

Kernel は初期値から到達する状態を調べ、その状態とバイトが決まったとき、公開する値に関係する整数の更新がアフィン変換で表せるかを検査する。対象は最大16フィールドの `i32`・`bool` の状態。最大3つの真偽値と、必要なら一つの整数フィールドを有限の状態として扱い、最大64状態まで探索する。結果は、有限の状態で決まる真偽値、または整数フィールドのアフィン式として比較する。32ビットの折り返しも含む。同じ公開関数・基準版の複数の結果フィールドは、有限状態の解析を共有できる。まとめて同値と確認できない場合は個々の条件を検査し、反例は影響を受けるフィールドに結び付ける。

この方法で単一の件数や真偽値を扱えない場合は、最大3つの `bool` を持つ状態を対象に、従来のソルバーによる検査を使える。この場合は、真偽値の更新と対象整数の増分がどの整数フィールドの現在値にも依存せず、結果が一つの整数と終端補正か、真偽値で決まることを検査する。得られた状態と更新は同じ比較処理に渡す。どちらの方法でも、違いを示すバイト列を両版で実行して結果を照合する。対応する構造の外にある場合や探索の上限に達した場合は、承認済みの同値性を未確認として扱う。 [実行例と発行の検査](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SCALAR_COMPATIBILITY.md#内部状態を変えて公開する件数を保つ)

## 改訂した要求の承認

### 受理範囲の改訂で既存の結果を引き継ぐ

公開関数が受理を表す真偽値をレコードで返すとき、保持要求に `preserve_result_from` の `domain` を設定できる。スカラーまたはレコードを引数とする純粋な計算と、有限状態として解析できる公開バイトレポートを対象にする。

```json
{"kind":"requirement","retained":true,"statement":"旧版が受理した入力とその結果を保つ","targets":[52],"preserve_result_from":{"commit":"0123456789abcdef0123456789abcdef01234567","domain":{"direction":"extend","accept":61}}}
```

`extend` は旧版が受理した全入力について、候補も受理し、観測値が一致することを確かめる。`restrict` は候補が受理する全入力を同じ方法で確認する。`accept` は両版で同じ公開 `bool` フィールド。観測値は既定で承認版の全フィールドを使う。`fields` に作業版のフィールド ID を並べると観測値を指定でき、空の配列なら受理の方向だけを検査する。

候補の受理範囲を特定の文法に限定するときは、その文法を記録した承認版から `accept` のフィールド同値性も保持する。発行前の照会では `review` の `section:"equivalence"` に `target` と `domain` を与え、対応する方向と観測値を照合できる。ネイティブ実行で確認した反例は `domain_compatibility` に表示する。スカラー・レコードの計算には既存のビットベクトル検査を使う。バイトレポートは有限状態とアフィンな観測値に解析できなければ未確認になる。

### 承認した出力条件を確定に使う

`postcondition` を保持要求に保存すると、指定した版の条件を、対象関数の全入力について検査する。`targets` は公開 SPG 関数一つ、または公開関数を含むモジュール一つ。`postcondition.commit` は同じ SPG を保持する承認済み Git コミットの完全な ID。`predicate` はそのコミットで公開されていた条件関数の ID。条件関数は対象と同じ引数に対象の戻り値を加えて受け取り、`bool` を返す。入出力にはスカラーと対応するレコードを使い、演算はその範囲の同値性検査と共通。

```json
{"kind":"requirement","retained":true,"statement":"承認した範囲内の結果を返す","targets":[52],"postcondition":{"commit":"0123456789abcdef0123456789abcdef01234567","predicate":61}}
```

モジュールを選んだ場合、各検証でその版のすべての公開関数に同じ条件を適用する。追加した公開関数も検査される。すべての公開関数が承認版の述語に合う署名を持ち、条件に合格することが確定の条件。同じ条件を別の公開関数やモジュールにも適用する場合は、それぞれに条件を宣言する。非公開関数は、公開関数の実装が参照する依存として検査する。以前の公開関数が引き続き公開されることまで求める場合は、[公開面を維持する同値条件](#承認した戻り値の互換性を発行条件にする)を併用する。

検証付きの `apply`、`deliver`、Git の構造統合、履歴修復の確定前にも検査する。`verify` の `postconditions` は各対象関数の判定を返し、モジュールを指定した場合は各行に `module` と `function` を示す。`postconditions_summary` は成立・違反・判断不能の判定数と先頭の例を返す。`strict:true` は違反と判断不能をエラーとして返す。成功した確定操作では `verified_postconditions` が要求 ID を返し、短い受領結果では `verified_postconditions_count` を返す。違反の診断 `postcondition_failed` には、両関数で確認した反例が入る。

発行時の条件の取り外しや付け替えは拒否する。条件を意図して改訂する場合は `plan_from` と [改訂対象の指定](#通常の発行と再試行)を使い、明示した承認版の条件が成立することを検査する。 [出力条件の検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/RESULT_POSTCONDITIONS.md)

### 互換性を維持する入力の範囲を組み立てる

`derive_compatibility_predicate` に公開関数、同じ引数を取る真偽値関数、生成する条件名を指定する。指定の真偽値関数が偽になる全入力について、同じ版の公開関数と結果が一致することを求める条件を、その関数と同じモジュールに作る。両関数は外部作用を持たず、戻り値の比較は `i32` または `i32` のフィールドからなるレコードに対応する。

```json
{"op":"derive_compatibility_predicate","function":52,"except_when":60,"name":"keep_existing_color_index"}
```

`apply` の `inserted` に入る条件 ID を確認し、例外の範囲と比較元を含むコミットを承認してから、その ID とコミットを保持要求の `postcondition` に記録する。例外内で新たに必要な挙動は、独立した条件や例として記録できる。証明の対象にできる実装の範囲は通常の事後条件と共通。 [QOI の例外を発行する試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/RESULT_POSTCONDITIONS.md#承認した入力だけで結果の変更を許す)

### 承認済みのフィールド対応を復旧する

`restore_result_fields` は `apply` または `deliver` の単独編集として実行する。`requirement` は保持した戻り値の同値性条件、`reference_commit` はレコードへの移行後に承認した完全な Git コミット ID。現行版と復旧元には同じ系統の追跡付き ID と同じ保持条件が必要になる。条件が指定する元の振る舞いは `preserve_result_from` が決める。復旧元のコミットからはフィールド対応を取得する。

```json
{"revision":8,"edits":[{"op":"restore_result_fields","requirement":52,"reference_commit":"0123456789abcdef0123456789abcdef01234567"}]}
```

Kernel は承認した出力との差をネイティブ実行で確認できた関数から、復旧元と同じ呼び出し、呼び出し先、引数位置のレコードを探す。 対応するバイト走査では、同じ更新の呼び出しと実装が続いている場合に、その更新が直接返すレコードも調べる。同じ型と値式の ID を持つレコードのうち、フィールドとの対応だけが変わった箇所を対象にする。関数に候補が一つなら値式と評価順を保って対応を戻す。ある関数に候補が複数あるか、全体に候補がない場合は `no_unique_result_repair` に判断材料を返す。修復した関数を間接的に使っていた公開関数も、修復後に合格することを確かめる。

確定前に、保持した同値性と保存済みのネイティブ条件を検査する。いずれかの確認に失敗すると確定済みの SPG は維持される。成功時は `result_field_repair` に復旧元と対象関数・レコードの件数を返す。復旧元の選定や意図した仕様の改訂は、承認手順に従う。

### 承認済みの旧実行結果を引き継ぐ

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
