# 初回リリースの準備

配布対象のコミット、ビルド環境、成果物を固定して検査する。処理系と SPG の版の関係は [版管理の方針](../README.md#バージョン管理) に記載する。

## 候補の検査

候補で `Cargo.lock` と例の変更が確定したら、作業ツリーの状態に依存しないソースアーカイブを用意する。以下のコマンドは対象プラットフォームで実行する。候補のコミットと対応する版番号を渡す。

```sh
mizume_source=$(git rev-parse '<候補のコミット>^{commit}')
mizume_version=0.1.0
mizume_release_dir=$(mktemp -d)
mkdir "$mizume_release_dir/source"
git archive --format=tar --output="$mizume_release_dir/source.tar" "$mizume_source"
tar -xf "$mizume_release_dir/source.tar" -C "$mizume_release_dir/source"
(
  set -eu
  cd "$mizume_release_dir/source"
  cargo build --release --locked
  cargo test --locked
  python3 -m benchmarks.native.release_rehearsal \
    ./target/release/mizume "$mizume_version"
  python3 -m benchmarks.native.portable_file_clis
  python3 -m benchmarks.regression
)
```

リリース用の検査コードは候補と同じコミットの構造操作例と旧 SPG を使用する。Rosetta 向けのビルドでは Cargo に `--target x86_64-apple-darwin` を付け、対応する処理系を `release_rehearsal` と `portable_file_clis --binary` に渡す。証明を含む Python の回帰試験は Z3 を使用する。ネイティブや証明の期限が切れたときは、保存した診断と同時に実行したビルドを確認し、同じ成果物を単独で再試験する。 [依存ツールと試験](../benchmarks/README.md#実行)・[期限の校正](studies/NATIVE_DEADLINES.md)

各ビルドで、完全なコミット ID、ソースアーカイブと処理系の SHA-256、Rust と Clang の版、OS と実行アーキテクチャを記録する。同じツールチェーンの再ビルドでは、Cargo キャッシュの絶対パスも揃える。別のキャッシュに展開した場合、依存の診断位置が埋め込まれたバイナリのハッシュが変わり得る。成果物の SHA-256 は実際に配布するファイルから採取する。

## 予行の記録

初版は `0.1.0` を予定している。従来の予行で、macOS arm64 および Rosetta の x86_64、Debian aarch64 のビルドとネイティブ実行を確認した。ビルド、CLI と MCP の接続、旧 SPG の読み込み、履歴を参照する証明の再生成を記録している。 [従来の予行](measurements/native-portability/release-build/results.json)

追加の予行では `bbc3848` をアーカイブからビルドした。Rust 1.96.1 の macOS arm64 は異なる展開先でバイナリが一致した。Rust 1.89.0 の arm64 と、Rosetta で実行した Rust 1.96.1 の x86_64 でも CLI・MCP、旧 SPG 三件、作成と変更後の実行、README の TSV 出力を確認した。ファイル CLI の独立採点は 1.96.1 の両アーキテクチャで各261件が通った。 [追加の予行と SHA-256](measurements/native-portability/release-build/bbc3848.json)

重いビルドを並行した初回の arm64 の回帰実行は Rust 93/94、Python 338/340 だった。Rust の一件はネイティブ検証が期限切れになり、Python の二件では合成・証明の判定が期待と異なった。該当する3件は、ビルドを重ねない再実行で通過した。Rosetta の Rust は94/94。追加の予行は後続修正や Linux 各環境の発行判定には使わない。

編集確定と証明による修復の変更を含む `29f0ecc` でも、ソースアーカイブから macOS arm64 をビルドした。ビルドと検査を順次に実行し、Rust の単体・統合94件、Python 341件、ファイル CLI の独立採点261件をすべて通過した。CLI と MCP の版番号、旧 SPG 三件、作成・変更・TSV の動作も確認した。 [更新版の検証記録](measurements/native-portability/release-build/29f0ecc.json)

公開範囲とライセンス、同梱依存の表示、配布先を確定したうえで、検査したコミットの注釈付きタグ、成果物とハッシュ、互換性の範囲と制約を含めたリリースノートを発行する。Git 履歴を参照する保持条件は、配布物に承認版の履歴が揃っているか確認する。
