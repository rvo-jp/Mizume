# 配布と検証

配布対象のコミット、ビルド環境、成果物を固定して検査する。処理系と SPG の版の関係は [版管理の方針](../README.md#バージョン管理) に記載する。

## 技術プレビューの配布範囲

技術プレビューは GitHub で配布する。配布物は、タグで固定したソース、macOS arm64 用の処理系バイナリ、構造操作からネイティブ実行まで再現できるデモ。リリースノートに必要なツール、確認した機能と環境、デモの手順を記載する。Linux と Rosetta の利用者には予行で確認した範囲を示す。 [構造操作のデモ](../examples/README.md)

Mizume 本体は [Apache-2.0](../LICENSE)。ソースに含む第三者由来のコード・資料と、バイナリに含む依存の利用条件・表示を確認する。

## v0.1.0 の公開記録

`e2d002e` を注釈付きタグ `v0.1.0` に固定し、`rvo-jp/Mizume` でプレリリースとして公開した。添付ソースから macOS arm64 の処理系をビルドし、バイナリ、デモ、ライセンス表示を同梱した。添付ソースは Cargo の定義とロックファイル、処理系、ノード参照、デモ、取得した版を示すファイル、配布用 README を含む。バイナリには、対象環境向けに解決した Cargo 依存のライセンス・通知ファイルと Rust 標準ライブラリの通知を含む。 [GitHub リリース](https://github.com/rvo-jp/Mizume/releases/tag/v0.1.0)

完全なチェックアウトで Rust テスト94件が合格した。展開した配布バイナリで CLI・MCP、旧 SPG 3件、作成・変更のデモ、ファイル処理の独立採点261件、発行・事前検証・MCP 記録の回帰32件を確認した。公開 URL から認証なしで添付物を取得し、SHA-256 を照合して、ダウンロードしたバイナリで TSV のデモを実行した。 [配布物の SHA-256 と検証記録](measurements/native-portability/release-build/v0.1.0.json)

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
  mizume_target_dir=${CARGO_TARGET_DIR:-target}
  if [ -n "${CARGO_BUILD_TARGET:-}" ]; then
    mizume_target_dir="$mizume_target_dir/$CARGO_BUILD_TARGET"
  fi
  mizume_binary="$mizume_target_dir/release/mizume"
  cargo build --release --locked
  cargo test --locked -- --test-threads=1
  python3 -m benchmarks.native.release_rehearsal "$mizume_binary" "$mizume_version"
  python3 -m benchmarks.native.portable_file_clis --binary "$mizume_binary"
  python3 -m benchmarks.native.portable_file_clis --components --binary "$mizume_binary"
  python3 -m benchmarks.regression
)
```

リリース用の検査コードは候補と同じコミットの構造操作例と旧 SPG を使用する。Rosetta 向けでは `CARGO_BUILD_TARGET=x86_64-apple-darwin` をエクスポートして実行する。Python の回帰試験も同じ設定で処理系をビルドする。共有ライブラリを Python プロセス内で読む試験では、Rosetta 上で実行する x86_64 の Python を使う。証明を含む Python の回帰試験は Z3 を使用する。ネイティブや証明の期限が切れたときは、保存した診断と同時に実行したビルドを確認し、同じ成果物を単独で再試験する。 [依存ツールと試験](../benchmarks/README.md#実行)・[期限の校正](studies/NATIVE_DEADLINES.md)

各ビルドで、完全なコミット ID、ソースアーカイブと処理系の SHA-256、Rust と Clang の版、OS と実行アーキテクチャを記録する。同じツールチェーンの再ビルドでは、Cargo キャッシュの絶対パスも揃える。別のキャッシュに展開した場合、依存の診断位置が埋め込まれたバイナリのハッシュが変わり得る。成果物の SHA-256 は実際に配布するファイルから採取する。

## 予行の記録

`0.1.0` の macOS arm64 の予行では、Cargo のキャッシュを揃えて異なる展開先からビルドし、同じバイナリを得た。Rust 1.89.0 でも旧 SPG 三件、CLI・MCP、作成・変更後のネイティブ実行と TSV 出力を確認した。 [最初の予行](measurements/native-portability/release-build/results.json)・[ビルドの再現性](measurements/native-portability/release-build/bbc3848.json)

過去の予行では、ビルドや回帰の並行実行中に、ネイティブ検証の期限切れ、証明の未確定、共有ライブラリの観測値の欠落が生じた。該当した試験は、同じ処理系で単独の再実行により通過した。履歴修復と証明を含む別の版でも、順次に実行して Rust 94件、Python 341件、ファイル CLI 261件をすべて確認した。 [更新した版の記録](measurements/native-portability/release-build/29f0ecc.json)

処理系のコミット `f5ca1a78` から作った Git のソースアーカイブを macOS arm64 に展開してビルドした。CLI、MCP の接続、構造操作での作成と修正、旧 SPG 三件、README の TSV 出力を照合した。旧ファイル CLI の249件の実行と12件の出力保持は、このアーカイブから作ったバイナリで確認した。同じ処理系で、順次実行した Rust 試験96件と Python の全回帰482件が通過した。Rosetta でも CLI・MCP、旧 SPG、デモ、旧ファイル CLI の261件を確認した。 [アーカイブと処理系のハッシュ](measurements/native-portability/release-build/f5ca1a78.json)

### 修正版の四環境での検査

外部資源の無効化契約と履歴修復の確定を修正した `c15759b` の同じソースアーカイブを、四環境でビルドした。CLI と MCP の版、旧 SPG 三件、構造操作で作成・変更したネイティブ実行ファイル、README の TSV 出力を全環境で確認した。 [候補と成果物の SHA-256](measurements/native-portability/release-build/c15759b.json)

| 実行環境 | Rust | Rust テスト | Python 回帰 | ファイル CLI 独立採点 |
| --- | --- | ---: | --- | ---: |
| macOS arm64 | 1.96.1 | 94/94 | 343/343（全回帰） | 261/261 |
| macOS x86_64（Rosetta） | 1.96.1 | 94/94 | 89/90、追加252/253（失敗した各1件は単独再試験3/3） | 261/261 |
| Debian aarch64（仮想機） | 1.89.0 | 94/94 | 343/343（全回帰） | 261/261 |
| Debian x86_64（QEMU） | 1.89.0 | 94/94 | 3/3（選択試験） | 261/261 |

ファイル CLI は新規構築・変更・修復で249件のネイティブ実行と12件の出力保持を照合した。

Rosetta の Python は x86_64 版を使い、外部アーカイブ・共有ライブラリ、契約検査と履歴修復に関わる90件を先に実行した。後日、同じソースアーカイブから再ビルドした処理系で、試験一覧から90件を除いた253件を実行した。二回を合わせて343件を網羅した。

Debian x86_64 では GNU のクロスツールと QEMU のユーザーモードを使用し、今回の変更に関係する三件を別途実行した。測定範囲は動作と互換性。Linux で失敗していた四件は、試験で共有ライブラリ名を macOS の拡張子に固定していたため、共通の命名規則に揃えた。macOS arm64 では、同じ Cargo キャッシュを使い、別のディレクトリにソースを展開して再ビルドした。二つの処理系のバイト列と SHA-256 が一致した。

Rosetta の一括試験では、共有ライブラリの初回観測で、一つの入力に対する二回の実行のうち一回が既定の2秒で期限切れになり、観測を拒否した。追加試験では、発行候補の比較中に、C 関数の保持条件を検証する実行が同じ2秒の上限に達し、発行を止めた。単独再試験は、それぞれ失敗時と同じ処理系を使った。 [Rosetta の区間計測](studies/NATIVE_DEADLINES.md#rosetta-で共有ライブラリを読み込む場合)

### 現行ファイル処理アプリの発行

`--components` は `apps` のコンポーネントを個別に組み立て、依存を検証してから、保存した入出力を通過した実行ファイルを発行する。確認した条件数をSPGと照合し、配置された実行ファイルのSHA-256とアーキテクチャを確認する。製品コミット `a27fd5c6` で、四環境とも19アプリ・266条件が通過した。コンポーネントと発行したSPGのSHA-256は全環境で一致した。 [macOS arm64](measurements/native-portability/file-components/macos-arm64.json)・[macOS x86_64](measurements/native-portability/file-components/macos-x86_64.json)・[GNU/Linux aarch64](measurements/native-portability/file-components/linux-aarch64.json)・[GNU/Linux x86_64](measurements/native-portability/file-components/linux-x86_64.json)

macOSではarm64をホストで、x86_64をRosettaで実行した。GNU/LinuxではDebian 13.8のaarch64仮想環境で、aarch64を直接実行し、x86_64のglibc実行ファイルをGNUクロスツールでリンクしてRosettaのLinuxユーザーモードで実行した。四環境でMCP、構造操作による作成と修復、公開例の実行を含む配布予行が通った。Linuxの両環境では既存の4製品を初回構築・変更・修復する249件のネイティブ実行と12件の出力保持、ファイル関連の46件も通った。物理x86_64での性能は別途測定する。

macOS arm64とGNU/Linux aarch64では、同じ版でRust試験96件とPythonの全回帰491件ずつが通った。両環境ともネイティブ呼び出しの期限を12秒にした。macOSの共有ライブラリ試験は、負荷のある既定期限の実行で時間切れになり、単独の再実行で通過した。Linuxの最初の仮想環境ではゲストのファイル読み取りに異常が生じたため、確認済みのルートをメモリ上に展開して全件をやり直した。

外部の静的アーカイブとのシンボル衝突を防ぐ修正 `7bbd5017` は、macOS arm64のアーカイブ24試験、出力保持6試験、アプリの発行266条件で確認した。修正前後で19アプリの実行ファイルとSPGのSHA-256は一致した。

発行済みの `jsonl-redact` と `csv-redact` のSPGを標準入力、標準出力の順に改訂し、各改訂で入口と既存条件のIDを引き継いだ。標準出力の追加では、直前の Git 版を `preserve_from` に指定し、旧版の17件・22件と各2件の新しい条件を照合した。先に発行したバイナリのハッシュも同じだった。入力が開いたまま後続レコードの不正が確定した場合は、標準出力を空のまま診断を返した。

## 配布物の確認

配布に含める依存関係のメタデータは `cargo metadata --locked --format-version 1` で確認する。配布コミットと実際に配布するバイナリで、macOS arm64 のビルドとデモを確認する。検証したコミットに注釈付きタグを付け、成果物と SHA-256、互換性の範囲と制約を含むリリースノートを公開する。Git 履歴を参照するデモでは、承認版まで取得する手順を示す。
