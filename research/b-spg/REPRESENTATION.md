# Research B ― プログラムの正本に何を記録するか
<!-- authority: agent -->

## 表現を選ぶための問い

[正本の核の候補](PROGRAM_CORE.md)は、実装を構成する宣言、変更で維持する意味、確定した履歴を、必要な範囲だけ保持する条件を示す。[正本に残す判断](PROGRAM_CONTENT.md)は三表現を同じ連続編集で比べる。[カタログのネイティブ対照](CATALOG_PROGRAM.md)で、観測や権限を変えた継続的な実行を照合する。

| 調べたいこと | 対照と根拠 |
| --- | --- |
| 公開する操作でどんな成果や名前を作れるか | [公開操作から構成できる処理と名前](OPERATIONS_AND_NAMES.md) |
| 選んだ成果に必要な計算・検査・取得先 | [台帳と件数表](LEDGER_PUBLICATION.md#台帳で比べる二つの表現)・[供給元の選択](DECISION_EVIDENCE.md#どの供給元を待つかも成果の条件から導く) |
| 計算や選択の意味を保った実装の差替え | [演算の法則と、再構成できる式の形](EQUATIONAL_REPRESENTATION.md)・[型を越えて使う列操作](GENERIC_SEQUENCES.md)・[数値の観測点](NUMERIC_OBSERVATIONS.md)・[近似誤差の相関](APPROXIMATE_OBSERVATIONS.md)・[再帰](CONSTRUCTIVE_RECURSION.md)・[不在と順序](CONFIRMED_ABSENCE.md)・[計画を選べる条件](SEMANTIC_BINDINGS.md)・[公開操作の範囲での等価性](PROOF_SCOPE.md)・[旧操作への適応を導ける条件](OPERATION_ADAPTATION.md)・[入力の分割と合成](SEGMENTED_EXECUTION.md) |
| 誰が何をいつ選べ、その根拠で公開できるか | [選択を支える観測](DECISION_EVIDENCE.md)・[主体別の観測と共同出力](LOCAL_DECISIONS.md)・[同じ選択を確定する主体別の観測](COORDINATED_SWITCHES.md)・[改訂手順の正本](REVISION_PLANS.md#二つの正本)・[保存状態を変えた後の計画](REVISION_PLANS.md#保存状態を差し替えた後も同じ計画を使う) |
| 共同の条件と実行順、同時に扱う資源 | [同じ補完に課す要求](INCOMPLETE_DESIGNS.md)・[局所検証](REQUIREMENT_COMPOSITION.md)・[撤回できる数値制約](REVOCABLE_BOUNDS.md)・[共有容量](RESOURCE_SCHEDULES.md)・[記憶領域の共用](STORAGE_REUSE.md) |
| 個別の要求が受理されるか、どの資源を引き続き使えるか | [成否の契約](RESOURCE_ACCEPTANCE.md)・[資源の引渡し](RESOURCE_ASSIGNMENT.md) |
| 公開まで値をどう持ち、何が読まれるか | [成果の保持](OUTCOME_VALUES.md)・[借用と寿命](BORROWED_VALUES.md)・[順序付きの逐次公開](ORDERED_PUBLICATION.md)・[公開世代と物理領域](PUBLISHED_SNAPSHOTS.md) |
| 作用順と共同の公開・観測 | [作用順の契約](EFFECT_ORDER.md)・[一括公開](ATOMIC_OBSERVATIONS.md)・[確定を照合する証拠の隠蔽](PROVENANCE_INTERFACES.md)・[利用側に分かる情報](PUBLICATION_VISIBILITY.md)・[進行の約束](PROGRESS_CONTRACTS.md)・[時間内に開始する条件](TIMED_START.md) |
| 同じ実行から取り込んだ履歴の合成 | [履歴の切点と記録の版](HISTORY_COORDINATES.md) |
| 同じ参照を扱い、いつ実アドレスを固定するか | [公開参照の同一性](OBSERVABLE_IDENTITY.md) |
| 既存の約束を保つ編集とモジュールの差替え | [公開操作を共有する場合](MODULE_INTERFACES.md)・[受け手の旧状態を隠した更新記録](UPDATE_RECORDS.md)・[独立に実装できる操作群](MODULE_DECOMPOSITION.md)・[編集の意味](PROGRAM_EDITS.md)・[元データの更新](VIEW_UPDATES.md)・[他ビューを保持する更新](INDEPENDENT_VIEW_UPDATES.md)・[整数の編集条件](INTEGER_EDITS.md)・[重なり合う編集グループ](EDIT_GROUPS.md)・[集計の変更](EDITABLE_AGGREGATES.md) |
| 配送の切替と、再開時に必要な情報 | [配送形式の切替](LIVE_REVISION.md)・[保存状態](RETAINED_STATE.md)・[再開時に共有する選択](CHOICE_OBSERVATIONS.md)・[環境間の保存状態](PORTABLE_STATE.md) |
| 過去の外部操作への責務と監査 | [確定・再送・残務](EXTERNAL_COMMITMENTS.md)・[割当ての改訂](ALLOCATION_REVISION.md)・[過去の選択の再評価](COUNTERFACTUAL_REVIEW.md)・[実際の処理の再集計](COUNTERFACTUAL_REVIEW.md#同じ処理記録を別の重みで集計する)・[後続を保つ取消し](SELECTIVE_REPAIR.md) |
