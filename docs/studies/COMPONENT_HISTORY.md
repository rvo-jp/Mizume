# コンポーネントから発行時の旧版検査を再現する
<!-- authority: agent -->

Research A の試作として、`gtfs-calendar-check` の旧版を再構成し、承認済みの条件を引き継ぐ。アプリの正本はコンポーネントで、標準モジュールはピンで参照する。既存の `deliver` の `preserve_from` は展開済みの同名SPGをGitから読む。コンポーネントだけを保存したコミットで使うと `history_snapshot_unavailable` になった。手作業で展開済みSPGを追加すると、既存の検査を実行できた。 [検査済みCSVの利用方法](../../apps/gtfs-calendar-check/README.md#取込に組み込む)

## 試した方式

検査手順が、承認済みコミットからコンポーネントと依存のスナップショットを読み、一時Git履歴に旧版と承認計画を組み立てる。同じ手順で候補を用意し、Kernelの既存の `deliver` に渡す。旧版の入力・診断と新旧の発行条件の照合はKernelが行う。一時履歴は検査が終わると廃棄し、展開済みSPGの履歴をプロジェクトに追加する必要がない。

既存の組み立ては、ノードを詰めて割り当てる。中央のノードが消えると、それ以降に割り当てた条件にも別の番号が付く。試作では空のグラフに組み立てる場合に、コンポーネントの局所IDを維持できるようにした。依存の取り込みには別のID領域を使い、同じアプリの条件を局所IDで照合する。

## 判定

| 変更 | 既存の割り当て | 局所IDを維持 |
| --- | --- | --- |
| `--emit csv` を加え、承認したヘルプだけ改訂 | 旧16例と1条件を保持 | 旧16例と1条件を保持 |
| 出力判定を件数で表し、内部の式を一つ削除 | 既存2条件が改訂、1条件が欠落と判定されて発行を拒否 | 旧20例と1条件を保持 |
| `--emit standard` を加え、承認したヘルプだけ改訂 | 未試行 | 旧19例と1条件を保持し、新版の26例を検査 |
| 候補から後半の不正を検査する保存条件を削除 | 未試行 | 条件574の欠落を検出して発行を拒否 |
| `--emit csv` の追加時にヘルプの変更を承認対象に含めない | 未試行 | 旧ヘルプとの差を検出して発行を拒否 |

この試作が減らすのは、承認版の再構成、条件の対応付け、比較の実行。承認する製品上の変更は例ごとに指定する。Rust側もGitと固定したテストを使えるため、開発の総コスト差はこの試験から判断できない。 [最初の試行結果](../measurements/gtfs/component-history/results.json)

### 組み立て時の対応表を使う

第二の方式では、組み立て時の連番を維持する。承認版と候補を再構成するホストが、各ノードの元のファイルと局所IDを引き継ぎ、既存の割り当て追跡と発行検査を使う。発行基準は試作の起動側に置き、候補が承認計画を指定し直すと拒否する。Gitにあるコンポーネントと固定した依存から展開するため、履歴に展開済みSPGを重ねて保存する必要がない。

| 変更 | 通常の連番 | アプリの局所ID帯を予約 | 連番と対応表 |
| --- | --- | --- | --- |
| 出力モード追加と依存取り込み順の反転 | 承認済みヘルプの対応付けで拒否 | 旧19例と1条件を保持 | 旧19例と1条件を保持 |
| 公開したシグネチャを保つCSVモジュールの更新 | 過去の保存条件との照合で拒否 | 旧26例と1条件を保持 | 旧26例と1条件を保持 |
| 同じ依存更新と取り込み順の反転。依存の公開関数にファイル作用がないことを保持 | 未試行 | 承認済み条件の対象が変わったと判定して拒否 | 旧26例と2条件を保持 |

同じホストの承認を使い、条件574の削除、異なるプロジェクトの由来、承認していない計画への変更が拒否されることも確かめた。対応表を候補が自由に提出できる方式は基準に使えない。試作の由来はこの製品の固定パスと局所IDに基づくため、同じ局所IDの再利用、モジュールの移動、別のスナップショットから共有する依存については設計が残る。対応表を既定の照会に大量に返さず、信頼した組み立ての内部で扱う方向で検討する。 [由来に基づく発行の結果](../measurements/gtfs/component-history/origin-projection.json)

## 再現

公開リポジトリから、候補と承認計画を含む五つの研究枝を取得する。各処理系は対象の固定コミットから別々にビルドする。

```sh
git fetch origin research/component-history-verification research/extended-calendar-history \
  research/component-origin-projection research/calendar-approval-plan research/gtfs-rust-reference
replay=$(mktemp -d)
git worktree add --detach "$replay/history" 5df432f31c657a9a433da75bbb997f185d2419e1
git worktree add --detach "$replay/reserved" 62c2375541b6c40a44e5d46b5c99ce5316dbfad9
git worktree add --detach "$replay/origins" f6bd08f1127fca30075fc00e1f6df5fe55e559be
for trial in history reserved origins; do
  (cd "$replay/$trial" && CARGO_TARGET_DIR="$replay/$trial-target" cargo build --locked --release --bin mizume)
done
```

内部の式を削除した候補 `d9631cfd` を、最初の処理系と同じ作業ツリーの検査コードで試す。既存方式を比較する場合は `--compact` を加える。

```sh
(
  cd "$replay/history"
  python3 -m benchmarks.files.gtfs_calendar.component_history \
    --compiler "$replay/history-target/release/mizume" \
    --baseline c4f70f36 --plan c4f70f36 --candidate d9631cfd
)
```

同じ候補で `--omit-requirement 574` を指定すると、承認済み条件が消える対照を一時入力内で作る。公開の出力モード追加を再現する場合は `--baseline b41f27be --plan c4f70f36 --candidate c4f70f36 --revise 511` を使う。

第二のフィードを受け入れる改訂では、`reserved` の作業ツリーと `reserved-target/release/mizume` に切り替え、同じ検査を実行する。引数は `--baseline c4f70f36 --plan 50c6113b --candidate 50c6113b --revise 511`。正例は改訂されたヘルプを除く旧19例と読み取り条件を保持した。後半の不正を検出する条件574を候補から削除すると、承認計画から漏れを特定し、実行ファイルを生成しなかった。 [正例と対照の記録](../measurements/gtfs/component-history/standard-columns.json)

組み立て時の対応表は `research/component-origin-projection` の `f6bd08f1` で再現できる。CSVモジュール更新の試行では既存の `0c7d25b6` の標準モジュールを旧版に選ぶ。局所ID帯を予約する対照は `origins` の作業ツリーで同じ検査コードに `reserved-target/release/mizume` と `--reserved` を渡す。通常の連番の対照は `--compact` を加える。

```sh
(
  cd "$replay/origins"
  python3 -m benchmarks.files.gtfs_calendar.component_origins \
    --compiler "$replay/origins-target/release/mizume" \
    --baseline 50c6113b --plan 50c6113b --candidate 50c6113b \
    --older-text 0c7d25b6 --reverse-dependencies --imported-rule
)
```

macOS arm64で認証なしの取得先から三版をビルドし、正例四件と拒否例四件を再現した。対応表で旧26例を満たした改訂を、局所IDの予約だけに切り替えると条件950の対象が変わったと判定された。

### 実装と独立した承認計画

`research/calendar-approval-plan` の `1e548801` は、旧実装 `c4f70f36` に新しい6例とヘルプの期待値だけを加えたコミット。実装済みの製品条件から、承認計画を事後に再構成して検査した。ホストがこの計画を固定すると、完成版は26例に合格した。ヘルプに新モードを記載するだけの `dd926506` は、実際の新モードが終了値64を返すため失敗した。候補から新条件908か旧条件574を削除しても発行は拒否された。

Rustの対照は、候補から独立に同じ承認版の26例を実行した。ヘルプだけを改訂した版を拒否し、完成版を受理した。この対照で照合したのは実行時の例。Mizumeの試作では、候補内の条件の維持と構造上の読み取り条件も照合した。意図を保存する費用、検査を更新する費用、エージェントの作業量は今後の比較に含める。 [独立した承認計画と結果](../measurements/gtfs/component-history/independent-plan.json)

対応表の試作を使う再現では `--baseline c4f70f36 --plan 1e548801 --candidate 50c6113b --revise 511` を指定する。`--candidate dd926506` にするとヘルプだけを改訂した対照を試せる。Rustの対照は `e81d7981` のヘルプ定数に `standard` を加え、他の実装を保った版を使った。
