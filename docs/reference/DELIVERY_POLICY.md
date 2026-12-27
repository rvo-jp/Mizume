# 発行環境の設定
<!-- authority: agent -->

発行を実行するホストが、成果物の種別、承認と資源上限、リンクする依存を固定する。 [発行要求と再試行](DELIVERY.md)・[外部の観測を検査する設定](NATIVE_PROBES.md)

## 発行に使う承認を環境で固定する

発行専用のプロセスで `MIZUME_RELEASE_POLICY` に JSON ファイルのパスを指定する。設定は `format:1`、`artifact`（`executable`、`dylib`、`static_archive`）と、承認条件またはファイル畳み込みの資源上限を少なくとも一つ持つ。承認条件は `preserve_from`、`plan_from`、`native_probe`、空でない `native_headers`。旧版と計画の承認は完全な Git コミット ID で指定する。同じファイルに `baseline_evidence`、`allow_toolchain_change`、`revise_requirements` または `revise_requirements_for` も設定できる。ファイルは16 KiBまで。

`deliver` が承認や成果物の種別を省略したときは設定から補う。指定した値が設定と異なると `release_policy_conflict` を返す。承認した改訂が設定に含まれる場合、同じ改訂だけを実施できる。応答には適用したファイルの `release_policy_sha256` が入る。通常発行・事前検証・候補選択は、検証を終え、SPG を確定する前に同じ設定ファイルのハッシュを照合する。異なれば `release_policy_changed` を返して確定と発行を中止する。正式発行と保持していた候補の発行では、成果物の SHA-256 を照合した後、出力を配置する直前にも確認する。その時点で設定が変わっていれば、確定済みの SPG を保持し、`artifact.status:"failed"` と `release_policy_changed` を返す。開始時に設定ファイルの読込み・構文・承認指定が失敗した場合は `invalid_release_policy` を返す。

## 配布先に合わせて畳み込みのバッファ上限を固定する

実行ファイルの `deliver` に `max_fold_buffer_bytes`（1〜8,388,608）を追加すると、その成果物で到達する各 `fold_file` と `fold_line_pair` の上限は、ノード上の `max_buffer_bytes` と指定値の小さい方になる。発行担当は同じ値を `MIZUME_RELEASE_POLICY` に指定できる。既存の SPG から配布先ごとに異なる上限で発行でき、`edits:[]` ならリビジョンは進まない。

```json
{"format":1,"artifact":"executable","max_fold_buffer_bytes":32768}
```

応答の `max_fold_buffer_bytes` は発行に使った上限。発行環境で固定した場合は、事前検証の SHA-256 が設定と成果物に結び付く。上限を変更したときは再度事前検証する。保存条件と必要な旧版の観測は、上限を適用した同じ候補で検査する。対象は `fold_file` と `fold_line_pair` の入力バッファ。 [ネイティブ実測](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FILE_FOLD_SCHEDULE.md#配布先の上限で同じ確定版を発行する)

## 証明できたファイル更新の参照表を生成する

実行ファイルの `deliver` または発行設定に `fold_lookup_budget_bytes` を指定する。生成した表を LLVM へ渡す際の合計バイト数の上限で、入力バッファ用の上限とは独立する。未指定、または表一枚分の1,028バイト未満の場合は元の更新を使う。

```json
{"format":1,"artifact":"executable","max_fold_buffer_bytes":32768,"fold_lookup_budget_bytes":1028}
```

`fold_file` の更新式に `(i32, i32) → i32` の関数呼び出しがあり、その第二引数に現在のバイトを直接渡す場合、Kernel が元の更新を観測して表を作る。すべての初期状態と0〜255のバイトについて Z3 で同値と確認できた呼び出しだけを差し替える。同じ更新が複数の対象呼び出しに使われる場合は一枚の表を共有する。通常の呼び出しは元の関数を使い、SPG は変わらない。

応答の `fold_lookup` に予算、使用した表のバイト数、証明できた更新数、置き換えた呼び出し数を返す。同値性が成立しない、証明が不明、ソルバーが利用できないなどの場合は元の更新を使い、`skipped` に理由ごとの件数を返す。発行時の保存例と必要な旧版の観測は、選んだ方式を含む同じ候補で検査する。発行設定に固定した場合は、表の有無を含む成果物と設定を事前検証のハッシュで照合する。 [導出と計測](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FILE_FOLD_SCHEDULE.md#元の更新関数から別の更新を導出する)

## 証明できたファイル更新を並列処理する

実行ファイルの `deliver` または発行設定に `fold_parallel_lanes`（1〜4）を指定する。これは呼び出し元を含め、一つの畳み込みで同時に処理できる区間数の上限。未指定または1ならワーカーを追加しない。1〜4を指定した場合、短いバイト履歴から妥当性と観測値が決まると証明できる更新は、同じ走査の中で複数バイトをまとめて処理できる。2以上で、状態とバイトをこの順に直接渡す `(i32, i32) → i32` の更新を対象に、元の順序で合成できる規則を導く。`i32` のレコードは、各フィールドの独立した更新を証明できる場合か、状態全体とバイトを受け取る関数がレコード全体の剰余アフィン変換だと証明できる場合に扱う。`bool` が1〜2個あり、ほかのフィールドが `i32` のレコードでは、真偽値の遷移と各計数値の増分が現在の計数値に依存しないことを証明できる場合に扱う。表の生成も指定した場合は証明済みの表を併用できる。 [結合規則の証明](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FILE_FOLD_SCHEDULE.md#更新式だけから区間の結合を導く)

初期値がリテラルのレコードでは、従来の結合を使えない場合にも、有限の制御状態と各整数の更新を SPG から調べる。本体が空でリテラルのレコードを直接返す初期化関数も扱う。次の整数を元の整数一つと定数の加算、または定数で表せるとき、入力の順に合成する区間要約を生成する。制御状態に含められるのは真偽値と、到達する値を有限に閉じられる整数一つ。この解析は外部ソルバーを使わず、到達状態、分類したバイト、生成する表の大きさを制限する。 [位置を引き継ぐファイル走査](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/FILE_FOLD_SCHEDULE.md#状態の位置を引き継ぐ並列走査)

```json
{"format":1,"artifact":"executable","max_fold_buffer_bytes":1048576,"fold_lookup_budget_bytes":1028,"fold_parallel_lanes":4}
```

実行時は一度の読み取りで保持した区間を共有する。256 KiB 以上の区間が二つ取れる場合だけ並列処理し、スレッドを開始できない区間は呼び出し元が処理する。条件に合わない更新、結合の証明が得られない場合、小さい入力バッファでは順次処理を使う。入力バッファの上限と読み取ったバイト数の計上はそのまま適用する。スレッドや結合用の補助領域は入力バッファとは別に使う。

応答の `fold_parallel` に `max_lanes`、加算の `additive_folds`、ビット線形の `linear_folds`、該当する場合はスカラーの剰余アフィン変換を使う `affine_folds` を返す。レコードは独立した複数の結合を使う `record_folds`、全体を一つのアフィン変換として結合する `coupled_folds`、真偽値の状態を引き継ぐ `finite_folds` に数える。そのうち先頭1バイトで状態が一致し、後続の計算を共有できる畳み込みは `reset_mode_folds` にも数える。元の整数を選んで引き継ぐ結合は `copy_folds` に数える。そのうち短い履歴からの走査を生成できた件数は `local_scans` に返す。適用できない畳み込みについては `skipped` に理由と件数を返す。結合規則が使えることを示す情報で、実際の入力でスレッドが稼働した数は実行時に決まる。発行設定で固定すると、同じ候補で保存例と必要な旧版の観測を検査し、成果物と設定を事前検証のハッシュで照合する。

## 承認した依存とヘッダー一式を固定する

発行担当は `native_headers` に、対象ターゲット用のアーカイブと、それに対応するヘッダー一式を固定できる。

```json
{"format":1,"artifact":"dylib","native_headers":[{"archive":12,
  "sha256":"0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
  "commit":"0123456789abcdef0123456789abcdef01234567",
  "header":"include/dependency.h","files":["include/dependency.h","include/types.h"]}]}
```

承認は16件まで。各項目は `native_archive` の ID、現在のネイティブターゲットで許可する SHA-256、完全な Git コミット ID、入口の `.h`、入口を含む1〜64件の付随ファイルを指定する。依存の同じ ID に複数のハッシュを承認できる。候補が固定するハッシュに対応するヘッダーと戻り値の条件を使う。同じ ID とハッシュの組は1件に限る。パスは SPG のディレクトリからの相対パス。指定コミットの通常ファイルを、各依存につき合計8 MiBまで、同じ相対配置で一時ディレクトリに復元する。Clang にはその配置とホストの標準ヘッダーを使い、`CPATH` と `C_INCLUDE_PATH` による追加探索を外す。

設定がある場合、候補のすべての C インポートと C 資源は承認した共有依存を参照する。未承認の参照は `unapproved_native_import`、対象ターゲットのハッシュが承認と異なれば `unapproved_native_archive`、Git に承認ファイルがなければ `invalid_native_header_approval` となる。Kernel は発行する候補の C 宣言をビルド前に照合し、確定済みの提出を `edits:[]` で発行する場合も同じ条件を適用する。成功応答の `native_headers` に、検査した依存 ID `archive` と `checked_import_symbols` が入る。アーカイブとヘッダーの組み合わせの承認は発行担当が行い、発行時に実際のアーカイブと保存した振る舞いも検査する。 [共同で使う二つのヘッダーを固定した発行](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/ZSTD_RESOURCES.md#承認した依存を確定後の発行に適用する)

### 公開入口が返す外部 API の結果を指定する

共有ライブラリを発行する場合、`native_headers` の各依存に `"return_from":[{"export":"decode_counts","import":"uncompress2_z"}]` を指定できる。公開 C シンボルと外部 C インポートのシンボルを名前で指定する。各依存につき32件まで。公開シンボルは承認全体で一意とする。候補の公開入口が正常に返る場合、その値が指定した承認済みアーカイブのインポートに由来することをコンパイル前に検査する。共有ライブラリ向けの規則を実行ファイルの発行に指定した場合は `invalid_release_policy` となる。

Kernel は関数の戻り式を辿り、内部関数への呼び出し、レコードのフィールド取得、ローカル変数を経由できる。同じブロックの直列の初期化・代入は実行順に追跡する。分岐、ループ、ファイル処理の状態値への書き込みなどで変わり得る変数の出所は未確認に戻し、その後の無条件の代入から追跡を再開する。指定した公開入口が見つからなければ `missing_approved_c_export`、結果の出所を確認できなければ `unproven_native_export_result` を返す。他の入口での呼び出しや、後で上書きされた値だけでは条件を満たさない。成功時は `native_headers` の各項目に `checked_export_results` が入る。引数や出力バイトが正しいことは、保存した要求とネイティブ試験で確認する。 [zlib の発行試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/ZLIB_COUNTS.md#新版-api-の利用を公開入口ごとに保持する)
