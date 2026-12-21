# 開発の進め方
<!-- authority: agent -->

## リポジトリの配置

| 場所 | 責務 |
| --- | --- |
| [`mizume/`](../mizume/) | CLI と MCP、Construction Kernel、SPG の意味論、ネイティブ生成、言語の契約試験、標準ライブラリ |
| [`apps/`](../apps/) | 実用アプリの構造、公開契約、保存条件と必要なネイティブアダプター |
| [`examples/`](../examples/) | 公開インターフェースを通じた利用例 |
| [`xtask/`](../xtask/) | ビルド・検査・入力の準備・配布候補の作成 |
| [`docs/`](.) | 現行仕様、利用手順、研究の判断根拠 |

ルートの Cargo ワークスペースは処理系と開発用ツールで依存の解決を共有する。`cargo build` の既定は処理系。`xtask` はアプリを組み立てる際、Mizume の公開 CLI を呼ぶ。処理系の内部型への依存を持たない。

## 日常の検査

Rust 1.89 以降と Clang を使う。全入力の同値性などソルバーを利用する作業では、承認した Z3 を `MIZUME_Z3` で指定できる。

```sh
cargo xtask check
cargo xtask check --apps --archives /path/to/native-archives
cargo xtask app build delimited-check /path/to/new-output
cargo xtask --help
```

`check` はワークスペースの Rust 試験、CLI・MCP、公開 TSV デモ、配布済み SPG の読込み、`delimited-check` の保存条件と独立照合を実行する。`--apps` は全アプリを発行し、それぞれの保存条件を実行する。対象環境に承認済みアーカイブが必要なアプリも含まれる。既にビルドした処理系を指定する場合は `--mizume` を使う。このとき Rust 試験は別工程で実行する。アプリの発行と配布候補は検証後に新しいディレクトリに確定し、既存の宛先を上書きしない。 [配布の操作](RELEASE.md)

新しい試験は既存の試験で見つけられない契約違反を検出できる場合に追加する。処理系の契約はできるだけ CLI または MCP から試し、個々のアプリの振る舞いはコンポーネントの保存条件に置く。研究の独立測定は [固定した研究資料](README.md#固定した研究資料) から再現できる。

## Linuxの短期検証

Linux固有のファイル動作、Cの連携、GNU/Linux arm64の配布候補を対象環境で確認する。Apple Siliconでは、必要な期間だけDebian 12 arm64のLima VMを作れる。以下は独立した作業用ディレクトリに8 GiBの仮想ディスクを用意する例。ソースや承認アーカイブは検査に使うものだけを転送する。 [Limaの導入手順](https://lima-vm.io/docs/installation/)・[macOSのVZドライバー](https://lima-vm.io/docs/config/vmtype/vz/)

```sh
vm_home="$(mktemp -d /private/tmp/mizume-lima.XXXXXX)"
LIMA_HOME="$vm_home" limactl create --name=mizume --vm-type=vz --cpus=3 \
  --memory=4 --disk=8 --mount-none --containerd=none --tty=false template:debian-12
LIMA_HOME="$vm_home" limactl start --tty=false mizume
```

ゲストには Rust、Clang、C/C++ の開発ツール、Git、検査に使う Z3 を用意する。Clang 16などの版付き実行ファイルは、`PATH` にある `clang` と `clang++` から利用できるようにする。公開前のコミットを検査するときは、既知の基準コミットを持つゲストへGitバンドルを転送し、対象コミットをチェックアウトする。配布候補では、対象コミットをゲストで `git rev-parse HEAD` と照合する。 [配布手順](RELEASE.md#候補の作成)

4 GiBのゲストでは、Rustの開発用ビルドを直列にするとメモリ上限内で検査できた。

```sh
CARGO_BUILD_JOBS=1 CARGO_INCREMENTAL=0 CARGO_PROFILE_DEV_DEBUG=0 CARGO_PROFILE_TEST_DEBUG=0 \
  cargo xtask check --apps --archives "$approved_archives"
```

配布の確認では、Rustの試験を実行した上で、`stage` が作った `payload/mizume` と `payload/native-archives` を `check --apps --mizume` と `--archives` に指定できる。配布に使う実行ファイルで全アプリを確認でき、検査用に同じ処理系をもう一度ビルドする手間を省ける。短期検証の `TMPDIR` を専用ディレクトリに置くと、配布検証で作る一時ビルドも作業領域の容量に含めて確認できる。

検証の記録にはOS、CPU、ClangとRustの版、コミット、確認した契約を残す。配布候補を作った場合は必要な成果物をホストへ戻す。作業用VMは検証を終えたら停止し、ゲストのディスクを削除する。

```sh
LIMA_HOME="$vm_home" limactl stop mizume
LIMA_HOME="$vm_home" limactl delete mizume
```

## ブランチ運用

統合先は `main`。別の作業と重なる場合は短命の作業ブランチと作業ツリーを用意する。変更の目的と守る条件を同じコミットから辿れるようにし、関係する検証を通してからプッシュする。配布ソースは注釈付きタグで固定する。

Cargo の成果物は `target/` に置く。検証の一時ファイルは検証中に限って保持し、比較を再現する根拠は対象のコミットを指定して参照する。
