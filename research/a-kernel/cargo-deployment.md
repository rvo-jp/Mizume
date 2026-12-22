# Cargo の配布構成から再検証先を導く

二つのライブラリを組み込むアプリで、片方の feature 要求を変更したところ、改訂していない側の公開値が変わった。Reader は `format` の任意依存 `engine` を有効にする。Optimizer の改訂は `engine?/compact` を転送する feature を一つ要求する。Optimizer 単体では `engine` が有効にならない。同じ通常依存の構成で Reader と組み合わせると、Cargo が要求を統合し、Reader が経由する `engine` も `compact` を使う。異なる要求が一つの実際のビルドにそろうことが、この変更の条件になる。 [Cargo の依存 feature](https://doc.rust-lang.org/cargo/reference/features.html#dependency-features)

守る条件は、配布時に Reader の `export_tag` が `stable` を返すこととした。旧版の三つの構成ですべて合格したあと、Optimizer のマニフェストだけを変更した。コードとローカル依存の解決は同じまま、resolver 3 を使った。

| 配布構成 | Reader が使う engine の feature | 改訂後の Reader | 試作の判断 |
| --- | --- | --- | --- |
| 二つとも通常依存 | 空 → `compact` | `compact` で不合格 | Reader の試験を再実行 |
| 二つとも通常依存で `compat` を有効 | `compat` → `compact, compat` | `stable` で合格 | Reader の試験を再実行 |
| Optimizer をビルド依存に配置 | 空 → 空 | `stable` で合格 | Reader の依存に差がないことを報告 |

Cargo の `--unit-graph` を同じ配布コマンドで旧版と新版から取得し、二つのルートから `reader` という依存を選ぶ。そこから Cargo が実際に選んだビルド単位を、各依存が使う extern 名でたどる。feature、Cargo が出力した他の単位属性、追加・削除された依存を照合する。同じ単位の組に複数の経路があるときは、短い経路の一つを根拠として返す。単位の配列番号やパッケージ名だけに依存しないので、同じクレートが通常依存とビルド依存で別にコンパイルされる場合も、それぞれ実際に使う単位をたどれる。 [Cargo のビルド単位グラフ](https://doc.rust-lang.org/cargo/reference/unstable.html#unit-graph) ・ [Cargo の依存解決規則](https://doc.rust-lang.org/cargo/reference/resolver.html#feature-resolver-version-2)

通常依存の構成では `reader → format → engine` に `compact` が追加された。ビルド依存の構成では、Optimizer の使う `format` と Reader の使う `format` が別の単位となる。Optimizer の側に要求が増えても、Reader の閉包は同じだった。この対照では Reader の試験が同じ関数を同じ入力条件で呼び、その関数が変更していない Rust コードと照合済みの依存だけに基づく。再現手順は、この条件のもとで構成が変化した二件の試験を選び、通常の Cargo 試験を三件すべて実行した結果とも照合する。`compat` 構成は試験が合格するが、グラフから出力条件を決定できないため再実行に含めた。

## 通常の Rust との比較

`cargo test -p report-reader` は単独の構成で合格した。Optimizer を単独で実行した結果は `no-engine` だった。`cargo check --workspace` も合格した。さらに `cargo test --workspace --all-features` では `compat` も有効になり、通常配布の不合格が隠れた。配布構成を明示した `cargo test -p report-app` ではこの不合格を検出でき、`cargo tree -p report-app -e features -i report-engine` では feature の要求元を追える。試作が引き受けるのは、配布ごとにその経路を人が検索する作業と、確認が必要な Reader の構成を選ぶ作業である。配布設定と試験を既に CI に登録しているなら、同じ Rust と Cargo で照合を組める。 [Cargo の feature の調べ方](https://doc.rust-lang.org/cargo/reference/features.html#inspecting-resolved-features)

通常の Rust で `compact` を追加の操作にし、既存の `report_tag` は `stable` を返し続ける修正も確認した。Optimizer だけが追加の操作を呼ぶ。修正後は Reader が `stable`、Optimizer が `compact` を返し、失敗していた配布試験が通った。修正前後の Cargo 単位グラフの JSON はバイト単位で一致した。この結果が、グラフの一致だけから振る舞いの証拠を引き継げるという一般化を退ける。 [Cargo の feature の加法性](https://doc.rust-lang.org/cargo/reference/features.html#feature-unification)

## 根拠が使える範囲

試作のインターフェースは、旧版と新版の Cargo 単位グラフと、配布ルートが直接使う依存名一つである。単一のルート、同じワークスペースの場所、同じ Cargo グラフ形式を前提にする。一つの単位に同名の依存が複数ある場合や、グラフが指定した依存を両方で見つけられない場合は照合を拒否する。JSON の空配列は、指定した依存から見える構成上の差がなかったことを表す。feature の要求を生んだマニフェストや、任意の Rust コードの意味は、この出力からは決まらない。

実際の改訂で旧試験結果を再利用するには、公開条件と、その条件に影響するソース・入力・環境も照合する。たとえばビルドスクリプトが渡した値を Reader の呼び出し側が使うなら、Reader の依存グラフだけではその値を確定できない。配布ビルドと試験で dev-dependency や feature の有効化が異なる場合も、実際の配布物に対する観測が要る。この対照には dev-dependency がない。三種類の構成のうち二件を再実行したことは確認した。独立した製品群で経路調査や再検証が何件減るかは未測定である。

## ソース入力の照合

Cargo の配布グラフに差がないとき、成果物の横に出る依存ファイル `.d` から、ソース変更で再検証する配布先を選べる場合がある。同じ試験用ワークスペースで三つの実行物のタグを観測し、ファイルだけを改訂した。Rust と Cargo 1.96.1 で確認した。 [Cargo の依存ファイル](https://doc.rust-lang.org/cargo/reference/build-cache.html#dep-info-files)

| 入力と変更 | Cargo が記録した事実 | 出力の対照 |
| --- | --- | --- |
| 通常アプリの `include_str!` が読む共有ファイルの内容を変更 | 三つの成果物のうち通常アプリの `.d` にだけファイルが載った | 通常アプリだけ `stable` から `format-v2` に変わった |
| ホストのビルドスクリプトが読む未申告の任意ファイルを追加 | ホスト成果物の `.d` にファイルも親ディレクトリも載らなかった | ウォームビルドは `stable`、別の出力先への新規ビルドは `first override` を返した |
| ビルドスクリプトに親ディレクトリの `rerun-if-changed` を追加し、同じ任意ファイルを追加・削除 | ホスト成果物の `.d` に監視ディレクトリが載った。作成したファイル名は載らなかった | ウォームビルドも追加後に `second override` を返し、削除後に `stable` へ戻った |

変更パスと `.d` の項目を完全一致で照合するだけでは、正しく申告したディレクトリに新しいファイルが増えた場合も取りこぼす。ファイルはそのパスに、監視ディレクトリはその配下に対する追加・変更・削除に照合する。ディレクトリは文字列の前方一致ではなく、パスの要素で判定する。以前のビルドでファイルがなかったという結果も、任意ファイルを使う処理では入力の一部になる。どの配布物が共有入力を使うかは、既に記録されている成果物ごとの根拠から導ける。 [Cargo のビルドスクリプト変更検出](https://doc.rust-lang.org/cargo/reference/build-scripts.html#change-detection)

この選択を再利用に使えるのは、ファイルの存在とディレクトリの内容を含む入力記録が完全で、実際の Cargo 構成、環境、観測手続きの前提も維持される場合である。ビルドスクリプトの未申告アクセスがあると、普通に全試験を再実行しても、古い成果物を試験することがある。今回の通常の Rust 対照では、親ディレクトリを Cargo に申告することでその不足を解消できた。試作に一般の `.d` パーサや入力の完全性を確かめる機構は追加しなかった。今回再現したのは、登録した観測に関係する入力変更を選択できる例と、ファイル名の一致だけでは選択が誤る例である。

## 同じ更新操作を別の Rust 製品に適用する

型の段階移行で使った `cargo-promote-dependency` を、独立した lockfile を持つ通常配布とビルド依存を分けた配布にも適用した。守る条件は、配布する Reader が `stable` を返すこと。両アプリでは、既存の Cargo 試験と確認用バイナリが同じアサーションを使うように一度だけ組み立てた。最初の lockfile、制約、二つのチェックを固定し、要求する Optimizer の Git 改訂だけを二回変えた。 [更新操作の設計](type-rollout.md#複数の-lockfile-を一つの操作で進める)

| 選んだ改訂 | 普通の Cargo で製品ごとに更新して試験 | 共有の更新操作 |
| --- | --- | --- |
| 任意依存に `compact` を弱く転送 | ビルド依存を使う製品は成功。通常配布は `compact` を出して失敗 | 同じ通常配布で失敗し、検証済み候補を残さなかった |
| 共通の Reader に互換モードを使い、Optimizer が明示的に `compact` を選ぶ | 二つとも成功 | 二つとも成功し、返された lockfile は通常の Cargo の結果とバイト単位で一致した |

更新操作に Rust の feature や帳票の知識を追加する必要はなかった。初回の型移行で扱った失敗は `Any` の受け渡し、今回の失敗は通常依存の feature 統合による結果の変更であり、両方を既存の確認結果から扱えた。解決済みパッケージ識別子の照合は変更範囲を確認する。公開値が保たれるかは製品の試験で確かめる。

配布先の登録と既存の試験を固定して `P` 件の配布に `R` 件の改訂を試すとする。この操作を使う人は、登録後に改訂を一回ずつ指定できる。すべての候補を検証するなら、実行する Cargo の更新と試験は最大 `P × R` 件ずつになる。今回の二件ずつの対照では、どちらの方式も四つの組み合わせを確認した。配布先別に更新・試験・候補作成を判断している運用では、登録後は改訂と支援範囲の変更だけを入力にできる。各配布先の正確な Cargo コマンド、失敗時の破棄、検証済み lockfile の引き渡しを共有 CI に既に登録しているなら、普通の Rust と Cargo でも同じ反復数で足りる。

複数製品で導入を比較する場合は、登録と確認用バイナリの初期整備を含め、その後の改訂と配布先追加で手書きした判断・コマンド・追加確認を数えられる。この対照では普通の Cargo 側が先に改訂をローカルへ取得しており、オフラインの更新操作に渡す改訂の取得費用も別途数える。対象の入力と確認する出力を両方式でそろえ、対応済みの CI に同じ共通操作がある場合も対照に含める。今回示せた範囲は、異なる失敗原因の二つの作業で、同じ更新操作のロジックを共有できたことまでである。

## 再現

リポジトリのルートで実行する。Rust と Cargo 1.96.1、および `nightly-2026-08-21` の Cargo 単位グラフで確認した。手元の別の nightly を使う場合はツールチェーン名を末尾に渡す。fixture は一時ディレクトリにコピーされ、生成物は処理後に削除される。

```sh
sh research/a-kernel/replay-cargo-deployment.sh
```

取得済みのグラフを照合する場合は、両方とも `cargo +nightly build -p <package> --bin <binary> --unit-graph -Z unstable-options` で用意する。以下の `reader` が Cargo 上の依存名に当たる。

```sh
cargo run --locked --manifest-path research/a-kernel/Cargo.toml \
    --bin cargo-deployment-impact -- before.json after.json reader
```

ソース入力の対照は通常の Cargo だけで実行できる。fixture のファイル名には空白を含め、Cargo が依存ファイルへ書くエスケープも確認する。

```sh
sh research/a-kernel/replay-cargo-source-inputs.sh
```

二件の改訂を、既存の Cargo 試験と共有の更新操作の両方で再現する。依存の供給元には一時ディレクトリ内の Git リポジトリを使う。

```sh
sh research/a-kernel/replay-promotion-reuse.sh
```
