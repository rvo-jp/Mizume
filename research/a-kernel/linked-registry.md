# Rust の配布バイナリにリンクされた処理を照合する
<!-- authority: agent -->

製品が必要とする処理は、コンパイル段階 `10/1` と検証段階 `20/1`。各クレートは段階の ID、契約版、呼び出す関数を一つの `Stage` に登録する。配布するアプリは `linkme` が収集したこの一覧を使って、実際に段階を実行する。製品の [必須段階](fixtures/linked-registry/app/required-stages.txt) と、配布バイナリにあるこの一覧を照合した。 [linkme の distributed slice](https://docs.rs/linkme/latest/linkme/struct.DistributedSlice.html)

## 実際に照合できたもの

| 対象 | 観測結果 |
| --- | --- |
| ホストの `cargo test --release` | 検証クレートをテスト時にリンクするため、製品の必須段階を比較する試験が合格した。 |
| 同じ Cargo 依存を持つ既定の配布バイナリ | 検証クレートを配布側から参照しないビルドでは、実行してもコンパイル段階だけが現れた。ホストの照合処理も `20/1` が足りないとして拒否した。 |
| 配布側でも検証クレートをリンクしたバイナリ | 一致として受け入れられ、実行しても二つの段階が現れた。 |
| x86-64 Linux と x86-64 macOS 向けの配布バイナリ | arm64 macOS のホストから、対象を実行せず、検証段階の有無に応じて同じ受け入れと拒否ができた。 |
| 同じ登録の検証関数を、検証を省いて返る実装へ改訂 | 一覧が一致するため照合に通り、実行結果は `validate` から `skipped` に変わった。 |

再現では Rust 1.96.1、`linkme 0.3.40` と `object 0.41.1` を用いた。配布バイナリはシンボルを除去した。Cargo は単体試験を通常のアプリとは別の実行形式にするため、release プロファイルで試験を実行しても、その試験が使う登録は配布バイナリと異なり得る。 [Cargo のテスト実行形式](https://doc.rust-lang.org/cargo/commands/cargo-test.html#description)・[object の読み込み API](https://docs.rs/object/latest/object/read/index.html)

## 共有する根拠

[登録の型](fixtures/linked-registry/registry/src/lib.rs) は `#[repr(C)]` で、対象の 64 ビット環境で 16 バイトとなることと、各フィールドの位置をコンパイル時に確認する。形式を識別する予約 ID と版のレコードも同じ一覧に含める。[照合処理](fixtures/linked-registry/admit/src/main.rs) は、対応する形式とアーキテクチャの実行形式から、版を示すレコードが一意に現れるデータ部分を見つける。この一覧を実行と照合で共有し、照合時には関数ポインタと同じレコードの ID と契約版を読む。リンク順に意味を持たせず、出現した組の集合と重複を、製品の必須段階と突き合わせる。 [Rust の C 表現](https://doc.rust-lang.org/reference/type-layout.html#the-c-representation)

判定の前提は、配布コードが同じ登録を入口に使い、対応する版のレイアウトで書き出すこと。予約レコードの一意性と形式を確認してから一覧を読む。最新版の関数が契約を満たすかは入力と結果の根拠が別に要る。登録に含まれる契約版は実装側の申告であり、別の関数に差し替えた場合まで照合は区別しない。

配布物を実行できる CI では、配布する実行形式を直接起動して同じ一覧を照合でき、その場で段階の動作も確かめられる。今回の処理は、ビルドホストで起動できないターゲットでも、同じ製品方針で配布物の受け入れ可否まで決められた。配布先や登録クレートが増えても、同じ形式を使う範囲では、製品ごとの必須段階を記述し、実際に配布するファイルに同じ検査を適用する。各製品のビルドで、含まれる段階と欠落の判定を共通の処理が返す。`linkme` と `object` を使う共有 Rust の CI でもこの処理を構成できる。

## 別々に更新するプラグインとホストの ABI を保つ

帳票ホストが動的ライブラリから通常の件数計算を呼び出す。供給側はあとから詳細計算を追加する。通常の Rust で `abi_stable 0.11.3` の prefix type を使用し、[再現](fixtures/abi-prefix/replay.sh) ではホストと供給側を別にビルドした。旧ホストを一度だけコンパイルして保存し、各候補を別プロセスで読み込んだ。配置を違えた関数は読み込み時点で拒否する。 [abi_stable の読み込み手順](https://docs.rs/abi_stable/latest/abi_stable/library/index.html#loading-the-root-module)・[prefix type の互換性](https://docs.rs/abi_stable/latest/abi_stable/docs/prefix_types/index.html#version-compatibility)

| 変更 | 実行対照 |
| --- | --- |
| 既存の prefix を保ち、詳細計算を末尾に追加 | Rust 1.96.1 の旧ホストで Rust 1.98.1 の新版を読み込めた。旧プラグインと新版の通常計算は、同じ旧ホストで全256入力が一致した。 |
| 末尾を知る新ホストから、追加前のプラグインを読み込む | 追加したフィールドのアクセサが `Option` を返す場合でも、フィールド数の照合で拒否された。実装ではホスト側が期待するフィールド数が供給側より多いと、prefix type でも不一致となる。 |
| 最初から詳細の有無を返す関数を同じ位置に置く | 新ホストは追加前後のプラグインを両方読み込み、同じ関数を呼んで旧版から `RNone`、新版から `RSome` を得た。 |
| 既存の関数へ渡す `ReportInput` にフィールドを加える | 旧ホストは ABI の不一致で拒否し、件数計算を呼び出さなかった。 |
| 同じ型・フィールド・ABI 版で、通常計算の補正値を変える | 旧ホストは読み込みに成功した。同じ入力255で以前の256に対し、改訂候補は257を返した。 |

末尾を追加する方式では、新版のホストを配布する前に、接続する供給側がその形を提供する必要がある。供給側を先にロールバックする場合も、新版が期待する形を使うホストを確認する。詳細の有無を答える関数を当初から共有していれば、両側の更新に共通の形を使える。ある利用側の処理が詳細を必須とするなら、その処理には詳細を提供する設定が必要である。 [abi_stable のフィールド数照合](https://docs.rs/abi_stable/latest/src/abi_stable/abi_stability/abi_checking.rs.html#234-244)

対照では通常計算の関数をインターフェースの非公開フィールドとコンストラクタで固定し、詳細だけを供給側から渡した。配布するプラグインが当初と同じ通常計算を持つ構築経路を使うなら、その契約は各ホストに書き直さずに済む。ABI の記録からは、実際に使われたコンストラクタや計算結果までは決まらない。Kernel が引き受け得るのは、各ホストの要求する形と機能、実際に配布するプラグインの配置と構築条件を照合し、成立する更新順を求める仕事である。動的な配置照合と能力の照会は既存の Rust ライブラリで行える。対照環境は arm64 macOS で、読み込み済みのプロセス内での差替えは扱っていない。

### 合格した ABI 照合をつなげられる条件

条件付きフィールドの比較では、`#[sabi(accessible_if = …)]` で一方から利用できない場合、そのフィールドの型を全面的には比較しない。[対照](fixtures/abi-prefix/api/tests/conditional_compatibility.rs) では、同じ位置・サイズ・アラインメントの `sample` を、旧版で利用可能な `u16`、中間版で利用不可の `u16`、新版で利用可能な `i16` にした。各版の組を独立に判定するため、実際の `abi_stable` の比較関数へ毎回新しい照合状態を渡した。旧ホストの形と中間版の形、中間ホストの形と新版の形はそれぞれ合格した。旧ホストの形と新版の形を直接比べると `sample` の型で拒否された。 [条件付きフィールドの比較規則](https://docs.rs/abi_stable/latest/abi_stable/derive.StableAbi.html#sabiaccessible_if--expression)

すべての配布先が中間版を経由しても、利用不可として照合した組の合格から、旧版を保持したホストと新しい供給側の適合性は導けない。独立した検査の結果を使い回すなら、比較した実際の型と利用条件を記録し、旧ホストが残る間はその要求へ適用できる証拠を使う。旧版の配置記述が残っていれば、新版の配置に直接照合できる。最初から同じ型の能力照会を維持する構成では、利用可否にかかわらず物理 ABI の型が揃い、別版へ運ぶ条件が減る。

## 再現

リポジトリのルートで、ホスト側のビルドと照合を再現できる。

```sh
cargo fetch --locked --manifest-path research/a-kernel/fixtures/linked-registry/Cargo.toml
research/a-kernel/replay-linked-registry.sh
```

クロスターゲットの標準ライブラリとリンカーを用意した環境では、スクリプト末尾にターゲット名を渡す。今回の Linux 向け ELF は、arm64 macOS の Rust ツールチェーンにある `rust-lld` を明示してビルドした。

```sh
host=$(rustc -vV | sed -n 's/^host: //p')
export CARGO_TARGET_X86_64_UNKNOWN_LINUX_MUSL_LINKER="$(rustc --print sysroot)/lib/rustlib/$host/bin/rust-lld"
research/a-kernel/replay-linked-registry.sh x86_64-unknown-linux-musl
```

別ビルドのホストとプラグインの対照は Rust 1.96.1 と 1.98.1 を使う。配置ごとに同じ保存済みホストを起動する。

```sh
sh research/a-kernel/fixtures/abi-prefix/replay.sh 1.96.1 1.98.1
```

条件付きフィールドの独立照合は次で実行する。

```sh
scratch=$(mktemp -d)
trap 'rm -r -- "$scratch"' EXIT
cargo test --locked --manifest-path research/a-kernel/fixtures/abi-prefix/Cargo.toml \
    -p report-api --test conditional_compatibility --target-dir "$scratch"
```
