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
