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
