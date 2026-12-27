# ネイティブの発行検査
<!-- authority: agent -->

発行担当が承認した観測器で成果物を実行し、結果列、連続範囲、複数回の呼び出しを検査する。`native_probe` と `history_independent` は [発行環境の設定](DELIVERY_POLICY.md#発行に使う承認を環境で固定する) に記録する。

## 既存のネイティブ試験を発行条件にする

信頼する発行環境の設定に `native_probe:{"executable":"/absolute/path/to/check","sha256":"…"}` を加えると、`deliver` は保存条件と互換条件を満たした候補を、承認した検査用実行ファイルへ渡す。検査用実行ファイルは、第一引数で候補の絶対パスを受け取り、合格時に終了コード0を返す。候補と検査用実行ファイルは一時領域にコピーする。検査用実行ファイルは、コピー後の位置でも起動できるように用意する。

承認ファイルと実行ファイルを発行担当が管理する。検査の開始前に承認したハッシュを照合し、終了コードまたは期限で不合格となった場合は、確定版と発行先を保持する。候補のコピーを検査が変更した場合も確定を拒否する。試験の期限は `MIZUME_NATIVE_TIMEOUT_MS` を使い、既定は2秒。macOS と Linux では期限を超えた検査のプロセスグループを停止する。発行に成功すると、`native_probe` に検査用実行ファイルと実際に発行した成果物の SHA-256 を返す。 [結果とファイルの検査](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_probe.py)

`native_probe` に `metrics:true` を指定すると、第2引数に計測値の出力ファイルのパスを渡す。`{"runtime_ratio":1.2,"maximum_ratio":3}` のように、名前と有限の数値の組を1〜16件、4 KiB以内の JSON で書く。名前は1〜48文字の ASCII 英数字とアンダースコア。成功時は `native_probe.metrics`、有効な計測値を伴う不合格時は `release_probe_metrics` で返す。終了状態と設定した観測条件を確認する。正常終了時に有効な計測値がない場合は `invalid_release_probe_metrics` で止まる。 [計測値と実行ログの試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/migration/test_release_probe_metrics.py)

## C 資源を使う公開入口にネイティブ検査を適用する

共有ライブラリの発行方針で `preserve_from` を指定し、`native_probe` に `"c_exports_using":{"resource":17,"abi_from":24}` を加えられる。 `resource` は承認版の `c_resource`、`abi_from` はその資源を使う承認版の C 公開入口の ID。検査用実行ファイルには候補ライブラリに続いて、検査する C シンボルを一行に一つずつ列挙したファイルの絶対パスが渡る。 `metrics:true` のときは、従来どおり第2引数が計測値の出力先となり、シンボル一覧は第3引数になる。

Kernel は確定候補の構造依存と関数呼び出しをたどり、直接または間接に資源を使う公開入口を選ぶ。承認版で同じ資源を使っていた入口も含めるので、候補から資源への参照を削除しても対象に残る。資源のタグ、取得と解放のシンボル、アーカイブへの結び付けは承認版と一致させる。対象の入口が欠ける場合や、引数・戻り値・公開引数の配置が承認した ABI と一致しない場合は、候補をコンパイルする前に `invalid_release_probe_coverage` で発行を止める。

成功時は `native_probe.checked_c_exports` に検査へ渡したシンボルを返す。発行担当は、対象の入口に共通の振る舞いを確認する検査用実行ファイルを承認する。どの入口で回復や永続化が成功したかは検査用実行ファイルで確認する。構造依存の探索は SPG に現れる範囲を対象とする。外部コードが独自に開始する処理や、共通の検査では扱えない公開 ABI は、発行時に別途確認が必要になる。 [SQLite での検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/C_HEADER_BINDINGS.md#資源を使う新しい公開入口にも保存結果の検査を適用する)

資源を介さない C 呼び出しから入口を選ぶ場合は `"c_exports_using":{"import":17,"abi_from":24}` を使う。 `import` は承認版の `c_import` の ID で、候補でも同じ宣言を参照する。共有依存のアーカイブのハッシュは既存の規則に従って更新できる。

公開するモジュール全体を選ぶ場合は `"c_exports_using":{"module":17,"abi_from":24}` を使う。承認版と候補の両方で、指定モジュールの関数を公開する C 入口を列挙する。新しい入口が以前の外部依存を使わない場合でも検査に含む。承認版の入口と ABI を維持し、同じ観測器で呼び出せる公開 ABI を使う。別のモジュールの入口には、その公開境界に合った発行条件を設定する。選択には `resource`、`import`、`module` のいずれか一つを指定する。 [SQLx の発行試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SQLX_STREAM_TERMINATION.md#モジュールの新しい公開入口を検査に加える)

## 共通の結果列から公開 API の検査を導出する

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

## 発行時に既存の結果列とビューを維持する

発行担当が、承認版の SPG と同じディレクトリに16 KiB以内の JSON を Git で保存する。内容は承認済みの `{"events":{…},"c_exports_using":{…}}`。ここでの `events` はビュー、明示ケース、使用する場合は生成結果のハッシュを含む完全な定義で、入口の選択を使わない契約では `c_exports_using` を省ける。後続の発行方針では同じコミットの `preserve_from` を指定し、`native_probe.events` に `{"baseline":{"file":"approved-events.json"}}` を設定すると、そのコミットに保存したケース・ビューと `follow_exports` の設定を使う。発行方針の `c_exports_using` は承認版の指定と同じにする。

新しいケースは `events.add_cases`、追加・変更する明示ビューは `events.set_views` に該当分だけ設定する。`add_cases` で承認済みのケース名を再利用すると、値が同じでも拒否する。継承元が変わる場合も、既存ビューの意味を変えるには `baseline.revise_views` に該当する公開入口を記載する。たとえば `{"baseline":{"file":"approved-events.json","revise_views":["fetch_v2"]},"set_views":{"fetch_v2":{"mode":"collect","channel":"row"}}}` で一入口の取得方法を改訂できる。従来の完全な `cases`・`views` と `baseline` を併記する設定も使える。

入力を持つ承認済みケースに状態検査を足すには、`events.add_states` に `{"insert":{"saved":[1,3,4]}}` の形でケース名と追加する状態グループを指定する。追加したグループはビューの `state` で参照し、そのビューが検査する全ケースに用意する。既存グループの値とケースの入力・結果列は承認版からそのまま使う。同じ値でも既存グループは `add_states` で指定できない。宣言済みのビューに追加する場合は `set_views` と `baseline.revise_views` で明示する。指定する改訂範囲には、継承で検査内容が変わる入口も含める。

承認済みの状態だけを変えるには、発行担当が `events.revise_states` にケース名、状態グループ名、新しい値を指定する。たとえば `{"baseline":{"file":"approved-events.json"},"revise_states":{"insert":{"saved":[1,3,4]}}}` で、`insert` の既存の `saved` を改訂する。入力・結果列と、指定外のケース・グループには既存の条件を使う。同じグループを見るすべてのビューに改訂を適用し、継承ビューも候補で実行する。改訂には、旧版に存在して検査されていたグループ、変更された値、新版でもそのグループを検査するビューが必要。ビュー自体の変更は従来どおり `baseline.revise_views` で承認する。合格時の `native_probe.revised_event_states` は改訂したケース名からグループ名の配列への対応。 [fmt の二段階の改訂](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FMT_STATE_REVISIONS.md)

既存ケースの入力・結果列を維持し、状態とビューには承認済みの改訂を適用する。追加ケースも承認版と同じ入力形式にそろえる。ビューも追加できる。承認済みの入口の選択条件を維持し、入口の自動選択とビューの継承を有効にしていた場合はその設定も維持する。ビューは継承を解決したうえでモード、チャネル、状態グループを比較する。`revise_views` には両版にある実際の変更だけを名前で列挙する。省略時は改訂を承認しない。指定外の改訂、既存ビューの削除、承認のない期待値の変更、余分な承認名は `release_probe_contract_changed` で拒否する。承認ファイルを読めない場合、内容が不正な場合、入口の選択条件が異なる場合は `invalid_release_probe_baseline` となる。改訂を承認しても候補を実行して全組を検査する。合格時の `native_probe.revised_event_views` に改訂したビュー名が入る。

依存の削除やモジュール間の移動で選択から外れた承認済みの公開入口には、初回の発行でもビューを明記する。明記がなければ `missing_release_probe_view` で拒否する。次の承認版にも明記したビューを保存すると、同じ入口の検査が続く。

発行方針の `native_probe.export_event_contract:true` を指定すると、発行に成功した応答の `native_probe.event_contract` から、次の承認版へ保存する JSON を取得できる。含まれるのは検査に使った条件を保存する `events`、設定している場合の `c_exports_using`、確定した SPG の `graph_sha256`。候補の観測値は期待値へ取り込まない。明示ビューを保存し、継承ビューは次回も SPG から導出する。旧版への参照と今回限りの改訂指定は保存しない。事前検証や不成立の発行では返さない。16 KiBの承認ファイルに収まらなければ `invalid_release_event_contract_export` で発行を止める。

発行担当は `event_contract` を空白を省いた JSON で保存し、対応する SPG と同じ Git コミットで承認する。ハッシュ付きの条件を別のグラフと組み合わせると、次回 `invalid_release_probe_baseline` で拒否する。 [SQLx の改訂試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SQLX_STREAM_TERMINATION.md#一つの入口だけの振る舞いの改訂を承認する)

## 承認した規則から結果列を生成する

発行環境で `native_probe.case_generator:{"executable":"/absolute/path/to/generator","sha256":"<実行ファイルの SHA-256>"}` を設定し、`events.generated_cases_sha256` に生成結果の SHA-256 を指定できる。新規の契約では `cases` と併用でき、生成したケースだけを使うなら `cases` を省略できる。既存の承認に初めて追加する場合は `events.add_generated_cases_sha256` を `baseline` とともに指定する。実行ファイルと生成結果のハッシュはいずれも64桁の小文字16進数。

発行前に、Kernel は発行環境が指定した生成器を一時領域にコピーしてハッシュを照合し、出力先の絶対パス一つを渡して実行する。生成器には候補成果物のパスを渡さない。生成器は通常の `cases` と同じ形式の JSON オブジェクトを、32 MiB 以内の通常ファイルに書く。出力は空白も含むバイト列のハッシュで照合する。初回承認時は発行担当が同じ生成器で出力を確認してハッシュを記録する。

生成したケースの名前は手書きのケースと重複できない。従来の結果列・入力形式・状態グループの検査を、両方を合わせた集合に適用する。観測器には従来どおり入力だけを渡す。生成ケースを使う契約の観測ファイルの上限は32 MiB。生成結果が承認値と異なる場合は `release_probe_generated_cases_changed`、構造やケースの組み合わせが不正な場合は `invalid_release_probe_generated_cases`。生成器の承認が欠ける場合、実行ファイルのハッシュが異なる場合、実行が正常終了しない場合、出力が所定のファイルでない場合は `invalid_release_probe_case_generator` で発行を止める。

`export_event_contract` の承認ファイルは、明示したケースと生成結果のハッシュを保存する。通常の後続発行では承認済みハッシュを維持し、同じ結果を再生する。既存の `add_cases` と `revise_states` は明示ケースに使える。 [SQLite の発行試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/SQLITE_PREPARE_SCOPE.md#承認したケースを生成して引き継ぐ)

生成結果の更新には、新しいハッシュを `events.replace_generated_cases_sha256` に指定し、`native_probe.previous_case_generator` で旧承認の結果を再生する実行ファイルを指定する。旧生成器の形式も `case_generator` と同じ。両生成器のファイルのハッシュと、各生成結果のハッシュを照合して比較する。既存のケース名・入力・結果列を保持したまま、新しい名前のケースを追加できる。

既存ケースの状態を改訂する場合は、`events.baseline.revise_generated_states:{"nan":["padded"]}` のように、変更を承認するケース名と状態グループを指定する。指定した状態は両版で検査され、実際に変更されている必要がある。ケースの削除や入力・結果列の変更、承認外の状態差、余分な改訂指定は `release_probe_contract_changed`。候補は新しい条件の全ケースで検査し、成功時は `revised_event_states` に変更した状態を返す。次の承認ファイルには新しいハッシュを保存する。 [fmt の公開版による比較](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FMT_STATE_REVISIONS.md#生成した条件に同じ改訂を適用する)

## 旧期待値に規則を適用して改訂を承認する

改訂するケースと新しい状態を旧期待値から導く場合は、`native_probe.revision_generator` に生成器の絶対パスと SHA-256 を指定し、`events.baseline.generated_revision_sha256` にその出力の SHA-256 を指定する。`replace_generated_cases_sha256` と旧・新版のケース生成器を使う更新で利用できる。この方式では `revise_generated_states` のケース名列挙を省く。

Kernel は先に旧ケース生成器の出力を旧承認のハッシュと照合する。改訂の生成器には第1引数で出力先、第2引数でその旧ケースを置いた JSON ファイルの絶対パスを渡す。新しい期待値や候補バイナリのパスは渡さない。改訂の出力は `{"case":{"state_group":[1,2]}}` の形式で、32 MiB 以内の通常ファイル。事前承認した出力とバイト単位で照合する。

Kernel は旧・新版で観測される変更済みの状態に限って、改訂の出力と新版の期待値が一致することを要求する。ここで指定された範囲以外では以前の入力・結果列・状態を維持する。成功時の `native_probe.generated_revised_states_count` は承認して照合したケースと状態グループの組数。指定した全ケースの実行検査も行い、次の承認には新版のケース生成結果のハッシュを保持する。 [fmt の広域発行試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FMT_STATE_REVISIONS.md#広域試験を発行条件にする)

## 分割を変更できる連続範囲を検査する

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

## 承認済みの例を異なる順番で実行する

発行環境を `{"format":1,"artifact":"dylib","preserve_from":"<承認済み Git コミットの完全 ID>","history_independent":[42]}` と設定すると、`deliver` は指定した C 公開入口の結果が直前の呼び出しから独立しているかを検査する。`history_independent` には承認版の C 公開入口 ID を最大8件指定できる。候補側も同じ ID、C シンボル、ABI を持つ必要がある。各入口に直接付いた、置換実行指定のない保持例を使う。入口ごとに異なる入力が2件以上必要で、全入口の順序付きペアは合計128件まで。上限を超えると `history_pair_limit`、入力が不足すると `insufficient_history_examples` となる。

同じ入口の入力を全順序で二つずつ組み合わせる。同じ入力の連続呼び出しも含める。各ペアの二つは同じプロセスで、ペアごとに新しいプロセスで実行する。どちらの結果も承認版の期待値と照合し、出力バッファの期待も検査する。入力が同じ保持例は一回の呼び出しにまとめ、各保持例の期待値を検査する。成功応答の `history_independent` は入口 `export`、入力数 `inputs`、実行した `pairs` を返す。失敗時の `native_history_failed` は `history_pair` に承認版の二つの保持例 ID を返す。通常の単発検査も実行する。

この設定は呼び出しごとの結果が独立する公開入口向け。指定した例の長さ2の系列を検査する。複数の入口をまたぐ状態共有や、状態を段階的に引き継ぐ処理には、別途対応する系列の検査が必要になる。 [TurboJPEG の発行試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/TURBOJPEG_MODE_STATE.md#承認した例を並べ替えて回帰を拒否する)
