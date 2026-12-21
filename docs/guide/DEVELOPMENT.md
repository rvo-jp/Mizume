# 開発の進め方
<!-- authority: agent -->

## リポジトリの配置

| 場所 | 責務 |
| --- | --- |
| [`mizume/`](../../mizume/) | CLI と MCP、Construction Kernel、SPG の意味論、ネイティブ生成、言語の契約試験、標準ライブラリ |
| [`apps/`](../../apps/) | 実用アプリの構造、公開契約、保存条件と必要なネイティブアダプター |
| [`examples/`](../../examples/) | 公開インターフェースを通じた利用例 |
| [`xtask/`](../../xtask/) | ビルド・検査・入力の準備・配布候補の作成 |
| [`docs/`](../README.md) | 文書の入口と、処理系の責務を示すアーキテクチャ |
| [`docs/guide/`](./) | 利用・開発・配布の具体的な手順 |
| [`docs/reference/`](../reference/) | 言語の意味論と操作の契約 |
| [`docs/research/`](../research/) | 研究目標、評価基準、設計判断の根拠 |

引数、応答、失敗時の処理などの仕様は参照文書に置く。ガイドの手順からは該当する契約を参照する。アプリ固有の利用条件は各アプリの README と保存条件に置く。

Rust の実装を分割するときは、変更を引き受けるモジュールの子に置き、親から必要な操作や型を公開する。型検査や変更レビューが使う共通の意味規則は、その規則を管理するモジュールから呼ぶ。処理系の契約を使う外部の呼び出し元には、CLI と MCP が入口になる。 [モジュールとインターフェース](../ARCHITECTURE.md#モジュールが公開する情報)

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

新しい試験は既存の試験で見つけられない契約違反を検出できる場合に追加する。処理系の契約はできるだけ CLI または MCP から試し、個々のアプリの振る舞いはコンポーネントの保存条件に置く。研究の独立測定は [固定した研究資料](../README.md#固定した研究資料) から再現できる。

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

短期検証の `TMPDIR` を専用ディレクトリに置くと、検証で作る一時ファイルも同じ作業領域の容量に含めて確認できる。macOSのLimaはベースイメージをインスタンスと別のキャッシュに置く。 [Limaの保存場所](https://lima-vm.io/docs/dev/internals/#lima-cache-directory-librarycacheslima)

検証の記録にはOS、CPU、ClangとRustの版、コミット、確認した契約を残す。配布候補を作った場合は必要な成果物をホストへ戻す。作業用VMは検証を終えたら停止し、ゲストのディスクを削除する。

```sh
LIMA_HOME="$vm_home" limactl stop mizume
LIMA_HOME="$vm_home" limactl delete mizume
```

## ブランチ運用

統合先は `main`。別の作業と重なる場合は短命の作業ブランチと作業ツリーを用意する。変更の目的と守る条件を同じコミットから辿れるようにし、関係する検証を通してからプッシュする。配布ソースは注釈付きタグで固定する。

Cargo の成果物は `target/` に置く。検証の一時ファイルは検証中に限って保持し、比較を再現する根拠は対象のコミットを指定して参照する。

### SPG の Git 統合を設定する

分岐前に共有する SPG で `mizume track-ids project.spg.json` を実行し、その保存版をコミットする。次の設定は Mizume が PATH にある場合。各作業環境で Git のリポジトリローカル設定を行い、属性ファイルを共通起点で共有する。

```sh
git config merge.mizume.driver 'mizume merge-driver %O %A %B %P'
git config merge.mizume.recursive binary
```

```gitattributes
*.spg.json merge=mizume
```

[自動統合する条件](../reference/BRANCH_MERGE.md#自動統合する条件)を確認する。
