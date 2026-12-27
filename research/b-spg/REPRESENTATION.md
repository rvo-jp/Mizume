# Research B ― プログラムの正本に何を記録するか
<!-- authority: agent -->

## 表現を選ぶための問い

[正本に残す判断と実行から引き継ぐ事実](PROGRAM_CONTENT.md)で、同じ連続編集を完全な実装、契約と私有の実現、観測制約からの再構成で比較する。[カタログのネイティブ対照](CATALOG_PROGRAM.md)は、公開操作、観測の追加、旧記録を使える範囲を一つの実行経路で照合する。

二つの表現が同じプログラムを意味するかは、利用側が区別できる操作と観測で決まる。現在の出力が同じでも、公開参照の効力、途中で起きた作用、許される次の改訂が違えば、正本に残す意味は変わる。モジュールのインターフェースに利用側が頼る契約を置き、その契約で保つ観測を定めれば、内部の計算手順・格納・検証方法を差し替えられる余地が生まれる。 [公開参照と改訂の識別](OBSERVABLE_IDENTITY.md#実行の等価性と改訂の識別)・[外部参照の対応の根拠](IDENTITY_EVIDENCE.md)・[置換時に再利用できる検証](MODULE_INTERFACES.md#利用側の検証を再利用できる改訂)

| 調べたいこと | 対照と根拠 |
| --- | --- |
| 公開する操作でどんな成果や名前を作れるか | [公開操作から構成できる処理と名前](OPERATIONS_AND_NAMES.md) |
| 選んだ成果に必要な計算・検査・取得先 | [台帳と件数表](DESIGN.md#台帳で比べる二つの表現)・[供給元の選択](SEMANTIC_BINDINGS.md#どの供給元を待つかも成果の条件から導く) |
| 計算や選択の意味を保った実装の差替え | [演算の法則と、再構成できる式の形](EQUATIONAL_REPRESENTATION.md)・[型を越えて使う列操作](GENERIC_SEQUENCES.md)・[数値の観測点](NUMERIC_OBSERVATIONS.md)・[近似誤差の相関](APPROXIMATE_OBSERVATIONS.md)・[再帰](CONSTRUCTIVE_RECURSION.md)・[不在と順序](CONFIRMED_ABSENCE.md)・[計画と決定の時点](SEMANTIC_BINDINGS.md#実行中に後段だけを選び直す) |
| 誰が何をいつ選べ、その根拠で公開できるか | [選択を支える観測](DECISION_EVIDENCE.md)・[主体に分かれた情報](LOCAL_DECISIONS.md)・[保存状態を変えた後の計画](REVISION_PLANS.md#保存状態を差し替えた後も同じ計画を使う) |
| 共同の条件と実行順、同時に扱う資源 | [同じ補完に課す要求](INCOMPLETE_DESIGNS.md)・[局所検証](REQUIREMENT_COMPOSITION.md)・[撤回できる数値制約](REVOCABLE_BOUNDS.md)・[共有資源](RESOURCE_SCHEDULES.md)・[記憶領域の共用](STORAGE_REUSE.md) |
| 公開まで値をどう持ち、何が読まれるか | [成果の保持](OUTCOME_VALUES.md)・[借用と寿命](BORROWED_VALUES.md)・[順序付きの逐次公開](ORDERED_PUBLICATION.md) |
| 作用順と共同の公開・観測 | [作用順の契約](EFFECT_ORDER.md)・[一括公開](ATOMIC_OBSERVATIONS.md)・[利用側に分かる情報](PUBLICATION_VISIBILITY.md)・[進行の約束](PROGRESS_CONTRACTS.md) |
| 同じ実行から取り込んだ履歴の合成 | [履歴の切点と記録の版](HISTORY_COORDINATES.md) |
| 既存の約束を保つ編集とモジュールの差替え | [公開操作を共有する場合](MODULE_INTERFACES.md)・[独立に実装できる操作群](MODULE_DECOMPOSITION.md)・[編集の意味](PROGRAM_EDITS.md)・[重なり合う編集グループ](EDIT_GROUPS.md)・[集計の変更](EDITABLE_AGGREGATES.md) |
| 配送の切替と、再開時に必要な情報 | [配送形式の切替](LIVE_REVISION.md)・[保存状態](RETAINED_STATE.md)・[再開時に共有する選択](CHOICE_OBSERVATIONS.md)・[環境間の保存状態](PORTABLE_STATE.md) |
| 過去の外部操作への責務と監査 | [確定・再送・残務](EXTERNAL_COMMITMENTS.md)・[割当ての改訂](ALLOCATION_REVISION.md)・[過去の選択の再評価](COUNTERFACTUAL_REVIEW.md)・[実際の処理の再集計](COUNTERFACTUAL_REVIEW.md#同じ処理記録を別の重みで集計する)・[後続を保つ取消し](SELECTIVE_REPAIR.md) |

## 観測を記録する表現案

| 責務 | 正本と参照先を分ける理由 |
| --- | --- |
| プログラムの宣言 | 公開参照、入力の役割、成果と外部操作の契約、実行や改訂で共有される選択を定める。ここを変更したとき、参照していた保証から検証範囲を求める。 |
| 実際に起きた事実 | どの版を取得し、何を選び、どの作用が確定したかを対象・版・時点に結び付ける。外部の承認や結果不明の操作には、権限者または実際に操作したモジュールの説明が要る。 |
| 処理系が導くもの | 宣言と事実から、適用する義務、計算候補、検証の結果、必要な追加情報を求める。確定結果の説明に当時の判定を使うときは、照合に使った版と前提を事実に結び付ける。 |

操作列を宣言する表現、成果と義務を宣言する表現、観測可能な遷移を宣言する表現を比較する。どの表現でも、許す環境と公開される違いを揃えた上で、導ける判断、保存する事実、利用側が知る条件を確認する。候補が見つからなかったことと、契約が成立し得ないことは区別する。 [表現ごとの計画と保証](REVISION_PLANS.md#二つの正本)
