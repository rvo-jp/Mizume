# 配布と検証
<!-- authority: agent -->

配布対象のコミット、ビルド環境、成果物を固定して検査する。処理系と SPG の版の関係は [版管理の方針](../README.md#バージョン管理) に記載する。

## 公開リポジトリ
<!-- authority: user -->

Mizume の公開元は [rvo-jp/Mizume](https://github.com/rvo-jp/Mizume) とする。

## 技術プレビューの配布範囲
<!-- authority: agent -->

技術プレビューは GitHub で配布する。配布物は、タグで固定したソース、macOS arm64とGNU/Linux arm64用の処理系バイナリ、構造操作からネイティブ実行まで再現できるデモ。ソース添付はタグのGitツリー全体を展開できる形にし、文書と試料への相対リンクを保つ。リリースノートに必要なツール、確認した機能と環境、デモの手順を記載する。GNU/Linuxはglibcと動的依存の要件を示す。x86_64の利用者にはソースビルドと予行で確認した範囲を示す。 [構造操作のデモ](../examples/README.md)

Mizume 本体は [Apache-2.0](../LICENSE)。ソースに含む第三者由来のコード・資料と、バイナリに含む依存の利用条件・表示を確認する。

## v0.13.0 の公開記録

タグ `v0.13.0` に `12015f25` を固定した。両arm64添付に `gtfs-pathway-audit` を加えた。承認した駅構内データに対し、元のGTFS IDで発着点と停止設備を指定し、経路または到達できる停留所をTSVに保存する。照会の実行ファイルに外部ライブラリの承認アーカイブは不要。 [GitHubリリース](https://github.com/rvo-jp/Mizume/releases/tag/v0.13.0)・[点検の利用条件](../apps/gtfs-pathway-audit/README.md)

macOS 26.6.2とDebian 12.15で、それぞれRust試験104件、Python回帰590件、42アプリの発行条件604件を確認した。従来38アプリのSPGと実行ファイルは各環境のv0.12.0と一致した。ZIPとPMTilesの変更対象は、両環境で実データの出力を照合した。Macで最低Rust版1.89.0のデモを、Linux添付をDebian 13.7でも確認した。タグの配布ソースをGitなしで展開し、同梱した5アプリを両環境で再発行できた。

公開添付四点を認証なしで取得し直し、検証済みの候補とのバイト一致を確認した。取得した両OSの実行ファイルで、MBTA 2026-11-20版のDowntown Crossingで設備998が止まった際の迂回を照会し、同じTSVを得た。両環境で前版からの公開ソース差分は1,407バイトだった。 [添付のSHA-256と検証記録](measurements/native-portability/release-build/v0.13.0.json)

## v0.12.0 の公開記録

タグ `v0.12.0` に `8b5a4e1f` を固定した。両arm64添付の `zip-member` はZIP64で4 GiBを超える位置の小さなメンバーを扱う。配布物の組み立ては全添付とチェックサムを揃えてから宛先を確定する。 [GitHubリリース](https://github.com/rvo-jp/Mizume/releases/tag/v0.12.0)・[ZIPの利用条件](../apps/zip-member/README.md)

macOS 26.6.2とDebian 12.15で、各104件のRust試験、590件のPython回帰、41アプリの596件の発行条件を確認した。従来40アプリのSPGと実行ファイルは各環境のv0.11.0と一致した。macOSでRust 1.89.0によるCLI・MCP・旧SPGとデモを確認した。同じLinux添付をDebian 13.7でも実行した。バイナリの要件はmacOS 26.0以降またはglibc 2.34以降で、LinuxのベクトルCLIはシステムC++ライブラリも使う。

公開添付四点を認証なしで取得し直し、検証済みの候補との一致を確認した。取得した両OSの `zip-member` で4,546,108,579バイトのDINOv2の疎ファイルから `version` を取り出した。検証済みの候補でMBTA二版と独立したZIP32・ZIP64の35条件を確認した。前版からの公開ソース差分は、両環境で1,287バイトだった。 [添付のSHA-256と検証記録](measurements/native-portability/release-build/v0.12.0.json)

## v0.11.0 の公開記録

タグ `v0.11.0` に `0c5cff2e` を固定した。macOSとGNU/Linuxのarm64添付に、ローカルPMTilesから承認したMVTを選んで属性を保存する `pmtiles-vector-properties` を加えた。共有zlibと属性アーカイブを含む承認済みの依存四点と、対応する第三者通知を同梱した。 [GitHubリリース](https://github.com/rvo-jp/Mizume/releases/tag/v0.11.0)・[属性CLIの利用条件](../apps/pmtiles-vector-properties/README.md)

macOS 26.6.2とDebian 12.15のarm64で、Rust試験104件、Python回帰589件、41アプリの発行条件594件を確認した。従来40アプリのSPGと実行ファイルは各環境のv0.10.1と一致した。公開添付の四点を認証なしで取得し直し、候補とのバイト一致、添付の実行ファイルによるZCTA報告79行、Git履歴のない配布ソースからの発行を照合した。依存二点のいずれかを欠落・改変した場合は、アプリ発行とバイナリ添付の組み立てを拒否した。 [添付のSHA-256と検証記録](measurements/native-portability/release-build/v0.11.0.json)

macOSの添付は26.0以降を対象とする。LinuxはDebian 12.15と13.7で同じ添付を実行し、要求するglibcシンボル版は最大2.34。ベクトル版はシステムC++ライブラリも使う。最低対応のRust 1.89.0、macOSのRosetta、GNU/LinuxのQEMUでタグの処理系をビルドしてCLI・MCP、旧SPG三件とTSVデモを確認した。ベクトルCLIの承認アーカイブはarm64を対象とする。

## v0.10.1 の公開記録

タグ `v0.10.1` に `0bf6dc55` を固定した。引数をレコードにまとめるとき、保持例のbinary64と選択型の値を引き継ぐ。借用元を取り込む変更は診断を返し、保存済みSPGを保持する。両arm64添付には `release-diff`、`pmtiles-tile`、`zip-member` がある。 [GitHubリリース](https://github.com/rvo-jp/Mizume/releases/tag/v0.10.1)・[引数をまとめる操作](PROTOCOL.md#連続する引数をレコードにまとめる)

両arm64でRust試験104件、Python回帰588件、40アプリの発行条件585件を通した。40アプリのSPG・実行ファイルは前版と一致した。匿名で取得した添付四点を候補と照合し、取得した両OSの処理系で新規回帰2件を実行した。ソース2,080ファイルはGitと一致し、v0.10.0からのソース差分報告は両環境で1,385バイトだった。GNU/Linuxの同じ添付をDebian 12.15と13.7で実行し、glibcシンボル版は最大2.34だった。macOS同梱アプリは26.0以降を対象とする。

macOS arm64の最低対応Rust 1.89.0で同じソースをビルドし、CLI・MCP、旧SPG3件、TSVデモと新規回帰2件を確認した。RosettaとDebian 13.7のQEMUでも同じタグをビルドし、CLI・MCP、旧SPGとデモ、引数とレコードの回帰13件を確認した。Rosettaの最初の予行は60秒で止まり、同じ実行ファイルで再実行して通った。 [配布物と検証のSHA-256](measurements/native-portability/release-build/v0.10.1.json)

## v0.10.0 の公開記録

タグ `v0.10.0` に `9220d147` を固定した。両arm64添付に `release-diff`、`pmtiles-tile`、`zip-member` を同梱した。既定のシグナル処理を使う生成実行ファイルでは、OSのファイルサイズ上限で書込みが失敗すると終了値74を返し、名前付きの一時ファイルを破棄する。 [GitHubリリース](https://github.com/rvo-jp/Mizume/releases/tag/v0.10.0)・[ZIPの利用条件](../apps/zip-member/README.md)・[出力失敗の扱い](DESIGN.md#バイトバッファとファイル)

両arm64でRust試験104件、Python回帰583件、40アプリの発行条件585件を確認した。全回帰を開始した候補とタグの差は組み立て通知と配布文書。タグの完全なソースから組み立てを照合し、同じ処理系で全40アプリの発行結果とSHA-256が一致した。macOS同梱アプリの対象は26.0以降。GNU/Linuxの添付をDebian 12.15と13.7で実行し、ELFのglibcシンボル版は最大2.34。最低対応Rust 1.89.0では同じタグをmacOS arm64でビルドし、CLI・MCP、旧SPG三点とTSVデモを確認した。

両環境の同梱ZIPで独立した24条件とMBTA二版の出力を照合した。公開添付四点を認証なしで取得し直し、候補と一致した。取得したmacOS添付の `zip-member` だけで停留所表を再現した。v0.9.0からv0.10.0への報告は両環境で1,258バイト。ソース2,075ファイルの内容と実行ビットをGitと照合した。 [配布物と検証のSHA-256](measurements/native-portability/release-build/v0.10.0.json)

### x86_64でのソース発行

同じタグのソースからRosettaとDebian 13.7のQEMU向けに処理系をビルドし、CLI・MCP、旧SPGとデモを照合した。既定のファイルサイズ上限シグナルからの回復三経路、同梱対象三アプリの発行と独立条件を検査した。別に発行した大容量プロファイルは両環境でCMake・Gitの報告と境界21件がarm64と一致した。 [照合値](measurements/native-portability/release-build/v0.10.0.json)

## v0.9.0 の公開記録

タグ `v0.9.0` に `b37a9f42` を固定した。macOS・GNU/Linuxのarm64添付に単体ネイティブの `pmtiles-tile` と `release-diff` を同梱した。二本の実行ファイルと承認アーカイブは、対象コミットからの発行検査と組み立て後のバイトを照合した。 [GitHubリリース](https://github.com/rvo-jp/Mizume/releases/tag/v0.9.0)・[PMTilesの実行](../apps/pmtiles-tile/README.md)

macOS 26.6.2とDebian 12.15のarm64で、Rust試験104件、Python回帰582件、39アプリの保持例574件に合格した。macOSの同梱アプリは26.0以降向け。GNU/Linuxの三つの実行ファイルが要求するglibcシンボル版は最大2.34で、同一添付をDebian 13.7でも実行した。最低対応のRust 1.89.0では同一ソースをmacOS arm64でビルドし、CLI・MCP、旧SPGとデモを確認した。

両環境で展開した添付から二本を再発行し、PMTilesの独立検査16件と、Boston・Terrariumの出力を公式Go CLIと照合した。v0.8.0からv0.9.0へのソース差分は両環境で同じ1,539バイト。公開URLから四点を認証なしで取得して候補と照合し、macOSで取得したPMTiles実行ファイルでもBostonのPNGを再現した。ソース2,068ファイルと相対リンク2,477件、組み立ての拒否例9件を確認した。 [固定ハッシュと検証結果](measurements/native-portability/release-build/v0.9.0.json)

### x86_64でのソース発行

同じタグからmacOS 26.6.2のRosetta向けとDebian 13.7のQEMU向けに処理系をビルドした。CLI・MCP、旧SPG三件、TSVデモを確認し、`release-diff` の保存条件6件と独立検査15件・入力保護11件、`pmtiles-tile` の保存条件20件と独立検査16件を通した。開発版の `zip-member` も同じ処理系で発行し、保存条件11件と独立検査24件を通した。GNU/Linux x86_64では処理系が要求するglibcシンボル版は最大2.39、三アプリは2.34。 [ZIPの照合値](measurements/positioned-file-input/zip-member.json)

## v0.8.0 の公開記録

タグ `v0.8.0` に `2324c7c4` を固定した。同梱の `release-diff` は承認した圧縮バイトからtarを前進方向に検査する。展開後の全体を一時ファイルに書き出さない。ソース添付の `tools/build_application.py` で、アプリ名と処理系を指定し、依存の組み立てと保存条件を含む発行を一度に行える。 [GitHubリリース](https://github.com/rvo-jp/Mizume/releases/tag/v0.8.0)・[アプリの発行](../README.md#ソースに含まれるアプリを発行する)

macOS 26.6.2のarm64とDebian 12.15のarm64ユーザー空間で、Rust試験104件、Python回帰581件、38アプリの保存条件554件を確認した。展開したGNU/Linux添付は同じバイナリをDebian 13.7でも再検査した。処理系・同梱アプリが要求するglibcシンボル版は最大2.34。同梱macOSアプリの最低OSは26.0。最低対応のRust 1.89.0では、macOS arm64で同じ固定ソースをビルドし、CLI・MCP、旧SPG三件、構造操作とTSVのデモを確認した。

認証なしで公開URLから四点を取得し直して候補のバイトと照合した。ソースの2,062ファイルとリポジトリ内への相対リンク2,463件を確認した。展開した配布物で三本のアプリを再発行し、`release-diff` の独立検査15件と入力保護11件を通した。再発行したアプリのハッシュは、Clangが異なるDebian 12.15と13.7で異なり、保存条件は双方で一致した。v0.7.0からv0.8.0のソース差分はmacOSとDebianで同じ2,116バイトになった。別途、v0.6.0からv0.7.0の比較で、一ファイル8 MiBの制限下でも新版の実行ファイルが同じ1,764バイトの報告を生成した。 [配布物のハッシュと検証記録](measurements/native-portability/release-build/v0.8.0.json)

## v0.7.0 の公開記録

タグ `v0.7.0` に `8109c4aa` を固定した。同梱の `release-diff` は報告先と四つの入力の実体を置換直前に照合する。同じファイルを指定した場合はリンクを経由した別名も含め、終了値65と `output_input_alias` を返す。v0.6.0では報告で入力を置き換える経路があり、同版のリリース本文にも修正版への案内を加えた。 [GitHubリリース](https://github.com/rvo-jp/Mizume/releases/tag/v0.7.0)・[入力の保護](PROTOCOL.md#入力への上書きを拒否する)

GNU/Linux arm64の同梱物はDebian 12.15のユーザー空間でビルドした。同一の配布物から取り出した処理系とアプリをDebian 12.15と13.7で実行した。双方のカーネルはDebian 13.7の仮想環境と共有した。処理系と同梱アプリのELFが要求する最大のglibcシンボル版は2.34。macOS arm64は26.6.2で検証し、同梱アプリの最低OSは26.0。

macOSとDebian 12で配布した処理系を指定し、Rust試験104件、Python回帰576件、38アプリの発行条件553件を確認した。macOSの最初の全回帰では履歴関数から戻り値を得られず、一件が修復を拒否した。同じバイナリで単独再試験を通し、ネイティブ実行の上限を4.5秒にした全回帰も通した。最初の観測失敗の原因は確定できなかった。Debian 12の全回帰にはWAVEの拡張ヘッダーを検査できるPython 3.13.18を使った。macOS arm64では、最低対応のRust 1.89.0でも同じソースからビルドし、CLI・MCP、旧SPG三件とデモを実行した。

公開URLから四点を認証なしで取得し直した。検証済みの候補とバイトが一致し、タグの追跡ファイル2,052点と相対リンク2,446件も確認した。展開した両arm64向けのアプリで入力保護11件と、公開済み二版を含む従来の独立採点13件を確認した。v0.6.0からv0.7.0への報告は両環境で同じ1,764バイトで、追加11件と変更26件をGitと照合した。 [成果物のハッシュと検証記録](measurements/native-portability/release-build/v0.7.0.json)

続く開発コミット `f9750d0b` では、確定を延期する `tar-manifest` にも入力保護を適用し、履歴の参照版から観測を得られない場合は、実行状態か実行側の診断を返す。macOSとDebianのarm64でRust試験104件、Python全回帰578件、38アプリの発行条件554件を確認した。Python回帰には対象のバイナリを `--binary` で直接指定した。 [tar-manifest](../apps/tar-manifest/README.md#確認した入力)・[回帰の起動方法](../benchmarks/README.md#実行)

### x86_64でのソース発行

同じタグから処理系と `release-diff` を構築し、macOS 26.6.2のRosettaとDebian 13.7のQEMUユーザーモードで実行した。両者でCLI・MCP、旧SPG三件、TSVデモ、発行条件6件、独立採点13件、入力保護11件を確認した。v0.6.0からv0.7.0への報告は両arm64版とバイト単位で一致した。GNU/Linux x86_64の処理系が要求する最大glibcシンボル版は2.39、アプリは2.34。macOS x86_64のアプリの最低OSは26.0。実機の性能と他のOS版での実行はこの確認の範囲外。 [環境、発行結果、照合値](measurements/native-portability/release-build/v0.7.0-x86_64.json)

当時の手順を繰り返すと、RosettaのApple `libtool` は同じ全オブジェクトに対してシンボル文字列領域の末尾パディングだけが異なるアーカイブを生成した。既存の承認SHA-256を照合し、相違するパディングを当時のバイトに戻したアーカイブで、公開タグのSPGから発行した。開発版の生成手順は未参照のパディングをゼロに揃える。Rosettaで三回生成したアーカイブは一致し、これを承認した新しいSPGから旧承認のアーカイブを使う場合と同じ実行ファイルを得た。macOS arm64で再生成したアーカイブは公開版と同じ。 [生成時の処理](../tools/normalize_darwin_archive.py)・[索引の形式](https://github.com/apple-oss-distributions/cctools/blob/main/include/mach-o/ranlib.h#L46)

## v0.6.0 の公開記録

タグ `v0.6.0` に `54f2656a` を固定し、macOS arm64とGNU/Linux arm64の添付を公開した。両方に処理系、構造操作のデモ、`release-diff` と固定zlibアーカイブがある。macOS 26.6.2とDebian 13.7のarm64で確認した。macOSの同梱アプリは26.0以降向け。GNU/Linuxの処理系はglibc 2.39以降と `libgcc_s.so.1`、同梱アプリは `libstdc++.so.6` と `libm.so.6` も使う。 [GitHubリリース](https://github.com/rvo-jp/Mizume/releases/tag/v0.6.0)

両環境の配布処理系でRust試験103件、Python回帰575件、38アプリの発行条件552件を通した。添付したソース2,041点の内容とモード、文書の相対リンク2,417件を照合した。最低対応のRust 1.89.0でも同じソースからCLI・MCPとデモを確認した。x86_64は直前の開発コミット `4d55a3fd` のGNU/Linuxソースビルドで同じ38アプリとC引数対応の回帰2件をエミュレーション下で照合した。

公開URLから四点を認証なしで取り直し、ハッシュと両OSのTSVデモを確認した。両添付の `release-diff` は独立採点13件を通し、v0.5.0からの差分は追加14件・変更18件でGitと一致した。 [成果物のハッシュと照合記録](measurements/native-portability/release-build/v0.6.0.json)

後続の組み立て手順は、今回の実行ファイル、通知、承認済みアーカイブを使って検証した。二回の組み立てのハッシュが一致し、公開バイナリ添付は圧縮済みバイト、ソース添付は展開後の内容とモードが一致した。 [当時の組み立て方](https://github.com/rvo-jp/Mizume/blob/a0565a3de21d3dc9f21dc317e17a79333ce41f5c/docs/RELEASE.md#添付物の組み立て)

### Debian 12のユーザー空間でソースからビルドする

arm64のDebian 12.15（glibc 2.36）をDebian 13仮想マシン内のchrootで用意した。同じタグのソースをRust 1.96.1でビルドし、Clang 16でCLI・MCPのデモ、旧SPG三件、38アプリの発行条件552件を確認した。38件すべてのSPGがDebian 13版と一致した。共有ライブラリ、オブジェクト、静的アーカイブは別にリンクしたCクライアントで実行した。承認済みアーカイブは同じLinux添付から取得した。カーネルはDebian 13の仮想マシンと共有する。 [Debian 12のglibc](https://packages.debian.org/bookworm/arm64/libc6)・[Debian 12のClang 16](https://packages.debian.org/bookworm/arm64/clang-16)

公開添付の処理系は `GLIBC_2.39` を要求し、この環境では起動時にローダーが拒否した。公開添付の `release-diff` 単体は、二つの公開版の照合を含む独立採点13件を通した。同じソースを静的リンクしたmusl版は版番号を表示できたが、TSV例のネイティブ発行は `unsupported_host` で拒否された。GNU向けソースビルドの結果を記録し、公開済み添付はタグのまま維持する。 [環境、使用コマンド、照合結果](measurements/native-portability/release-build/bookworm-v0.6.0.json)

## v0.5.0 の公開記録

タグ `v0.5.0` に `af6a8e32` を固定し、第5回技術プレビューを公開した。macOS arm64の添付に処理系、デモ、`release-diff` と再発行用の固定アーカイブを同梱した。同梱アプリの最小OSはmacOS 26.0で、26.6.2で検証した。ソース添付にはタグのGitツリー全体が含まれる。 [GitHubリリース](https://github.com/rvo-jp/Mizume/releases/tag/v0.5.0)

同梱した処理系でRust試験103件、Python回帰573件、38アプリの発行条件552件を確認した。添付ソースからRust 1.89.0でも処理系をビルドし、CLI・MCPとデモを実行した。ソース2,027点のバイトとモード、文書の相対リンク2,400件を照合した。

公開後に三つの添付を認証なしで再取得し、候補とバイトが一致した。取得した `release-diff` で独立採点13件と二つの連続リリースの差分を再確認した。v0.4.0からv0.5.0への差分は追加14件・変更18件で、Gitの結果と一致した。 [配布物のハッシュと検証記録](measurements/native-portability/release-build/v0.5.0.json)

## v0.4.0 の公開記録

タグ `v0.4.0` に `609750bd` を固定し、第4回技術プレビューを公開した。`sha256-file`、`sha256-export`、`tar-manifest`、`zip-store` を追加した。macOS arm64とGNU/Linux arm64でSHA-256命令を生成できる。GNU/Linux arm64の実行ファイルは起動時のCPU能力に応じてSHA-256とCRCの実装を選ぶ。添付物はmacOS arm64の処理系とデモ、タグのGitツリー全体を含むソース、SHA-256。 [GitHubリリース](https://github.com/rvo-jp/Mizume/releases/tag/v0.4.0)

固定した処理系でRust試験103件、Python回帰573件、アプリ37本の発行条件547件と、別の4本の構築・改訂・復旧を独立に採点した261条件を確認した。最低対応のRust 1.89.0で添付ソースをビルドし、CLI・MCPとデモを実行した。公開v0.3.0で作成したWAVEのSPGを開き、入口と既存ノードのID、保存した33条件を引き継いで改訂した。

配布した3点を認証なしで取得し直し、候補とバイト単位で一致することを確認した。取得した処理系でTSVの実行ファイルを発行し、集計結果を照合した。この版で発行した4本を使い、二つの添付アーカイブの検査と保存、ソースtarの2,308要素の一覧、アーカイブを1要素にしたZIPも独立に照合した。 [成果物と検証記録](measurements/native-portability/release-build/v0.4.0.json)

## v0.3.0 の公開記録

タグ `v0.3.0` に `4b132ca0` を固定し、第3回技術プレビューを公開した。WAVEのスピーカー配置、6チャンネルPCMの生成、EOFで長さを確定する `wav-wrap auto` を使える。添付物はmacOS arm64の処理系とデモ、タグのGitツリー全体を含むソース、SHA-256。展開したソースで追跡ファイル1,985点の内容とモードを照合し、Markdownのリポジトリ内相対リンク2,318件に欠落がないことを確認した。 [GitHubリリース](https://github.com/rvo-jp/Mizume/releases/tag/v0.3.0)

固定ソースからRust 1.96.1でビルドした処理系で、Rust試験102件とPython回帰570件が通った。ネイティブアプリ33本の499条件と、初回構築・変更・復旧を含む4本の独立採点261件も確認した。最低対応のRust 1.89.0による別のビルドでCLI・MCPとデモが動作した。公開URLから添付物を認証なしで取得し直し、SHA-256と取得したバイナリのTSVデモ出力を照合した。 [成果物と検証記録](measurements/native-portability/release-build/v0.3.0.json)

## v0.2.0 の公開記録

`1394e7cb` を注釈付きタグ `v0.2.0` に固定し、第2回技術プレビューとして公開した。macOS arm64の処理系とデモ、処理系・アプリ・標準モジュールを含むビルド用ソース、SHA-256を添付した。配布したバイナリはRust 1.96.1でビルドし、macOS 26.6.2で検証した。別途、同じ添付ソースを最低対応のRust 1.89.0でビルドし、CLI・MCPとデモを確認した。 [GitHubリリース](https://github.com/rvo-jp/Mizume/releases/tag/v0.2.0)

固定したソースでRustの102件、添付バイナリで発行・MCPなどのPython回帰38件に合格した。添付バイナリのSHA-256はPython全566件を通した公開開発版と一致する。アプリ33本のネイティブ保存条件470件と、新規構築・変更・復旧を含む4本の独立採点261件も確認した。旧SPG3件を開いて内容を保持し、v0.1.0添付バイナリで作ったSPGもv0.2.0で再ビルドしてから改訂できた。公開後に添付物を認証なしで取り直し、SHA-256と、取得したバイナリのデモ出力を照合した。 [成果物と検証記録](measurements/native-portability/release-build/v0.2.0.json)・[同一バイナリの全回帰](measurements/native-portability/file-components/pcm-streaming.json)

## v0.1.0 の公開記録

`e2d002e` を注釈付きタグ `v0.1.0` に固定し、`rvo-jp/Mizume` でプレリリースとして公開した。添付ソースから macOS arm64 の処理系をビルドし、バイナリ、デモ、ライセンス表示を同梱した。添付ソースは Cargo の定義とロックファイル、処理系、ノード参照、デモ、取得した版を示すファイル、配布用 README を含む。バイナリには、対象環境向けに解決した Cargo 依存のライセンス・通知ファイルと Rust 標準ライブラリの通知を含む。 [GitHub リリース](https://github.com/rvo-jp/Mizume/releases/tag/v0.1.0)

完全なチェックアウトで Rust テスト94件が合格した。展開した配布バイナリで CLI・MCP、旧 SPG 3件、作成・変更のデモ、ファイル処理の独立採点261件、発行・事前検証・MCP 記録の回帰32件を確認した。公開 URL から認証なしで添付物を取得し、SHA-256 を照合して、ダウンロードしたバイナリで TSV のデモを実行した。 [配布物の SHA-256 と検証記録](measurements/native-portability/release-build/v0.1.0.json)

### GTFSの検証に必要な開発版

公開添付の `v0.1.0` を再取得してSHA-256を照合した。添付ソースの範囲は上記のとおり。現行のGTFS用コンポーネントを渡すと、配布バイナリは構造操作 `assemble_component` を `invalid_arguments` で拒否した。GTFSの再現には公開開発コミットで固定した処理系、コンポーネント、標準モジュール、取込手順を一組で使う。MBTAのアーカイブとNode.js、固定したnpm依存から初回配置と更新を再現できる。 [公開ソースからの再現手順](studies/GTFS_CALENDAR_INGEST.md#公開ソースから発行と更新を再現する)

展開したソースtarのパスとモード一覧は、現行の `tar-manifest` で確認できる。公開したv0.3.0のアーカイブを対象に、独立した読取りとGitのタグを照合した。 [ソースtarの照合](studies/BINARY_LAYOUT.md#公開済みソースtarを照合する)

開発版の `sha256-file` で公開添付物のダイジェストを求められる。`sha256-export` では公開値を指定し、一致したバイトだけを保存できる。v0.3.0の二つの添付物をそれぞれ検査し、ファイルと標準入力で同じバイトを確定した。 [承認値と照合した保存](studies/BINARY_LAYOUT.md#承認値と一致した添付物だけを保存する)

## 候補の検査
<!-- authority: agent -->

候補で `Cargo.lock` と例の変更が確定したら、作業ツリーの状態に依存しないソースアーカイブを用意する。以下のコマンドは対象プラットフォームで実行する。arm64の配布候補ではコミットと版番号を渡し、`release-diff`、`pmtiles-tile`、`zip-member`、`pmtiles-vector-properties` の承認アーカイブを用意する。絶対パスで指定した `MIZUME_NATIVE_ARCHIVES` に四点を置く。x86_64のソース予行では属性アーカイブを使わず、ほかの三点を対象環境に合わせて用意する。 [比較の依存](../apps/release-diff/README.md#発行)・[タイルの依存](../apps/pmtiles-tile/README.md#発行)・[ZIPの依存](../apps/zip-member/README.md#発行)・[属性の依存](../apps/pmtiles-vector-properties/README.md#ソースから発行)

```sh
mizume_source=$(git rev-parse '<候補のコミット>^{commit}')
mizume_version='<候補の版番号>'
mizume_release_dir=$(mktemp -d)
mkdir "$mizume_release_dir/source"
git archive --format=tar --output="$mizume_release_dir/source.tar" "$mizume_source"
tar -xf "$mizume_release_dir/source.tar" -C "$mizume_release_dir/source"
(
  set -eu
  : "${MIZUME_NATIVE_ARCHIVES:?Use the absolute path to the approved archive directory}"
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
  set -- --require-app release-diff --require-app pmtiles-tile --require-app zip-member --require-app gtfs-pathway-audit
  case "$(uname -m)" in
    arm64|aarch64)
      case "${CARGO_BUILD_TARGET:-}" in
        x86_64-*) ;;
        *) set -- "$@" --require-app pmtiles-vector-properties ;;
      esac
      ;;
  esac
  python3 -m benchmarks.native.portable_file_clis --components "$@" --binary "$mizume_binary" \
    --source-archive "$mizume_release_dir/source.tar" \
    --export-required-apps "$mizume_release_dir/verified-apps" > "$mizume_release_dir/components.json"
  python3 -m benchmarks.regression --binary "$mizume_binary"
)
```

リリース用の検査コードは候補と同じコミットの構造操作例と旧 SPG を使用する。Rosetta 向けでは `CARGO_BUILD_TARGET=x86_64-apple-darwin` をエクスポートして実行する。Python の回帰試験には、配布候補の処理系を `--binary` で直接指定する。共有ライブラリを Python プロセス内で読む試験では、Rosetta 上で実行する x86_64 の Python を使う。証明を含む Python の回帰試験は Z3 を使用する。ネイティブや証明の期限が切れたときは、保存した診断と同時に実行したビルドを確認し、同じ成果物を単独で再試験する。 [依存ツールと試験](../benchmarks/README.md#実行)・[期限の校正](studies/NATIVE_DEADLINES.md)

対応外のターゲットや承認アーカイブのディレクトリ自体を指定していない場合には `skipped` が出る。指定ディレクトリに対応するアーカイブが欠けるか、SHA-256が不一致の場合は発行に失敗する。配布するアプリはコンポーネント検査に `--require-app` で指定する。必要なアプリを検証できなければ、名前を `required_unverified` に出して失敗する。配布を伴わない検査では `--components` 単独で対応済みの範囲を確認できる。

`--export-required-apps` は未作成のディレクトリを指定する。検査が成功すると、同じ検査で発行した要求アプリをコピーし、実行ビットとSHA-256を照合する。配布の組み立てには、コマンドの成功後にこのディレクトリの実行ファイルと対応する `components.json` を使う。 検査済みの実行ファイルだけを配布物に含める。

配布候補から取り出した `release-diff` のSHA-256を、検査結果 `components.json` の `apps.release-diff.executable_sha256` と照合する。同じ実行ファイルを `python3 -m benchmarks.files.release_diff "$release_diff_binary" --inputs "$approved_release_inputs" --maximum-profile --protect-inputs` で独立に採点する。入力ディレクトリには、承認したv0.3.0とv0.4.0の添付物と各 `SHA256SUMS` を、タグ名ごとのサブディレクトリに置く。

駅構内点検の同梱版も検査結果で固定する。ソース添付の `python3 -m benchmarks.files.gtfs_calendar.station_pathways "$pathway_binary" "$mbta_feeds"` で元データと報告を照合する。入力ディレクトリに、試験が承認するMBTA二版のZIPを置く。集約済みのグラフはソース添付の準備コードで作り、実行ファイルだけで照会できることを確認する。 [入力と実測](studies/GTFS_PATHWAY_AUDIT.md)

各ビルドで、完全なコミット ID、ソースアーカイブと処理系の SHA-256、Rust と Clang の版、OS と実行アーキテクチャを記録する。同じツールチェーンの再ビルドでは、Cargo キャッシュの絶対パスも揃える。別のキャッシュに展開した場合、依存の診断位置が埋め込まれたバイナリのハッシュが変わり得る。成果物の SHA-256 は実際に配布するファイルから採取する。

## 予行の記録
<!-- authority: agent -->

旧版の予行記録と当時の検証資料はコミット `a0d61acb` にある。`git show a0d61acb:docs/RELEASE.md` で当時の手順と資料の位置を確認できる。

### ファイル処理アプリ19本の発行

`--components` は `apps` のコンポーネントを個別に組み立て、依存を検証してから、保存した入出力を通過した実行ファイルを発行する。確認した条件数をSPGと照合し、配置された実行ファイルのSHA-256とアーキテクチャを確認する。製品コミット `a27fd5c6` で、四環境とも19アプリ・266条件が通過した。コンポーネントと発行したSPGのSHA-256は全環境で一致した。 [macOS arm64](measurements/native-portability/file-components/macos-arm64.json)・[macOS x86_64](measurements/native-portability/file-components/macos-x86_64.json)・[GNU/Linux aarch64](measurements/native-portability/file-components/linux-aarch64.json)・[GNU/Linux x86_64](measurements/native-portability/file-components/linux-x86_64.json)

macOSではarm64をホストで、x86_64をRosettaで実行した。GNU/LinuxではDebian 13.8のaarch64仮想環境で、aarch64を直接実行し、x86_64のglibc実行ファイルをGNUクロスツールでリンクしてRosettaのLinuxユーザーモードで実行した。四環境でMCP、構造操作による作成と修復、公開例の実行を含む配布予行が通った。Linuxの両環境では既存の4製品を初回構築・変更・修復する249件のネイティブ実行と12件の出力保持、ファイル関連の46件も通った。物理x86_64での性能は別途測定する。

macOS arm64とGNU/Linux aarch64では、同じ版でRust試験96件とPythonの全回帰491件ずつが通った。両環境ともネイティブ呼び出しの期限を12秒にした。macOSの共有ライブラリ試験は、負荷のある既定期限の実行で時間切れになり、単独の再実行で通過した。Linuxの最初の仮想環境ではゲストのファイル読み取りに異常が生じたため、確認済みのルートをメモリ上に展開して全件をやり直した。

外部の静的アーカイブとのシンボル衝突を防ぐ修正 `7bbd5017` は、macOS arm64のアーカイブ24試験、出力保持6試験、アプリの発行266条件で確認した。修正前後で19アプリの実行ファイルとSPGのSHA-256は一致した。

発行済みの `jsonl-redact` と `csv-redact` のSPGを標準入力、標準出力の順に改訂し、各改訂で入口と既存条件のIDを引き継いだ。標準出力の追加では、直前の Git 版を `preserve_from` に指定し、旧版の17件・22件と各2件の新しい条件を照合した。先に発行したバイナリのハッシュも同じだった。入力が開いたまま後続レコードの不正が確定した場合は、標準出力を空のまま診断を返した。

### 0.2.0候補のローカル予行

現行の構造操作と標準モジュールを含むソースを `6559831b` に固定し、展開した作業領域から0.2.0候補をビルドした。macOS arm64とDebian aarch64でRust99件、Pythonの全回帰510件が通った。Rosettaでは対象を絞った17件が通った。三環境でCLIとMCPの版数、旧SPG3件の保持、構造操作のデモ、22アプリの発行323条件を照合した。旧SPGと22アプリの生成SPGは環境間で一致した。 [予行の候補と成果物ハッシュ](measurements/native-portability/release-build/rehearsal-0.2.0.json)

Debianの3 GiB環境で初回のテスト用コンパイルは強制終了した。同じソースを1ジョブ、テスト用のデバッグ情報なしでビルドすると全件が通った。Rosettaの初回予行はセッションの60秒上限に達し、同じバイナリの再試行では各セッションは2.1秒以内だった。配布物本体のビルドと試験用設定は区別して記録する。

続いて、同じ処理系を使ったMBTAの運行日照合をmacOSとDebianで確認した。この候補の検証はローカルで行っている。 [実フィードの引き渡し](studies/GTFS_CALENDAR_INGEST.md#利用者に見える運行日を確認する)

### 暦の標準モジュールと取込手順を含む候補

処理系の版を `930965c4` に更新し、macOS arm64とDebian aarch64でRust99件とPython514件を通した。三環境で22アプリ・323件を発行時に照合し、暦を共通化したアプリを除く21本は、前候補と実行ファイル・SPGのSHA-256が一致した。旧SPG3件、構造操作のデモ、Cからの共有ライブラリ・オブジェクト・静的アーカイブ呼び出しも三環境で確認した。

Rosettaで最初に二つのMCP交換が30秒で止まった。同じバイナリで対象12件をやり直すと通った。検査するコマンドの時間切れを記録する変更とGTFSの手順を含む `247f2fe8` では、同じ処理系を使ってDebianでPython518件を通した。検査したコミットと成果物のハッシュを記録した。 [三環境の記録](measurements/native-portability/release-build/rehearsal-civil-dates.json)

### 最低Rust版での確認

公開開発版 `49441422` を Rust 1.89.0 でビルドした。macOS arm64ではRust99件、Z3を含むPython全回帰524件、22アプリの323発行条件を通した。Debian aarch64ではRust99件、GTFSの12件と公開デモを確認した。macOS x86_64はRosettaで公開デモと22アプリの323件を確認した。初回のRosettaの予行はセッションの60秒で止まり、同じバイナリを単独で実行した再試行は通過した。 [コミット、環境、バイナリの記録](measurements/native-portability/release-build/minimum-rust-0.2.0.json)

### 範囲読取りを含む32アプリ

範囲読取りと対話出力を含む処理系 `8af9f32a` で、macOSとGNU/Linuxのarm64・x86_64それぞれで32アプリを発行し、計446件の保存条件を照合した。公開ソースの別チェックアウト `60723f95` を使うDebianでは、最低対応のRust 1.89.0で両アーキテクチャをビルドした。四環境でコンポーネントとSPGのハッシュが一致し、実行ファイルのランタイム設定8通りで、実際のオブジェクトの公開シンボルを検査した。x86_64の実行にはRosettaを使った。 [環境と成果物のハッシュ](measurements/native-portability/file-components/current-2026-12-01.json)

macOS arm64では直前の `c40a7484` でRust100件とPython558件の全回帰が通った。ランタイムのシンボル管理を変更した `8af9f32a` ではRust101件と関連するPython32件が通り、32アプリの実行ファイルとSPGが直前版とバイト単位で一致した。これらのmacOS回帰試験はネイティブの実行期限を4.5秒に設定した。

共有・静的ライブラリのバイト定数を許可した `a99938dc` は、macOS arm64でRust101件・Python559件、Debian aarch64でRust101件・関連するPython57件を通した。四環境の32アプリは、同じSPG・実行ファイルのまま446件の発行条件を通した。二つのx86_64環境では新機能を使うカタログを静的・動的に発行し、別にリンクしたC++クライアントで各21,080件を照合した。承認付きZIP取込を追加した後は、関連する11件をDebianで、対話出力まで含む26件をmacOSで実行した。 [環境と成果物](measurements/native-portability/file-components/current-2026-12-01.json)・[ZIP取込の検証](studies/INTERACTIVE_LINE_OUTPUT.md#承認済みzipから表を一件だけ確定する)

### PCM処理を含む現行33アプリ

開発版のWAVE読取りと長さ指定の生成を含むアプリを、macOSとDebianのarm64・x86_64で発行した。共通のPCMモジュールを使う版からの変更も含め、各環境で同じ470件の保存条件を照合した。 [使用したコミットと成果物](studies/WAVE_FRAMING.md#読取りと生成の形式条件を共有する)

## 添付物の組み立て

取り出すソースを完全なコミットIDで指定し、検証に用いた実行ファイルをターゲット別の入力ディレクトリに置く。組み立てにはPython 3.11以降と次のファイルを使う。

- `mizume` と [配布対象のアプリ](../tools/package_preview.py)、それぞれの固定アーカイブ `<SHA-256>.a`
- 同じ処理系ですべての同梱アプリの発行を確認した、候補検査で `--source-archive` の照合を受けた `components.json`
- 依存と対応環境を明記した配布用 `README.md`
- 候補ソースから `cargo metadata --locked --format-version 1 --filter-platform <target>` で取得した `cargo-metadata.json`。組み立て環境からCargoの各ソースと通知ファイルを参照できるようにする
- ビルドしたツールチェーンの `rust-standard-library/COPYRIGHT-library.html` と対応する配布条件、および固定したzlibの `zlib-<version>/LICENSE`

組み立て時に、対象環境と固定コミット、コンポーネント、処理系と同梱アプリのコピーを発行検査のSHA-256と照合する。固定アーカイブのSHA-256は候補コミットのSPGから読み取り、アプリ間で共有するものは一点だけ収録する。属性アーカイブの通知は同じコミットのアプリから取得する。 [属性の通知](../apps/pmtiles-vector-properties/notices/)

次に `git archive --format=tar` で候補の非圧縮tarを作り、全バイトのSHA-256を各環境の `components.json` と照合する。Gitの版や設定でtarが異なる場合は、組み立て側で作った同じtarを各環境に配り、新規の作業領域へ展開して候補検査に使う。入力tarと実行ファイルの照合に加え、同じ固定ソースから処理系をビルドした手順を記録する。旧版の添付を再組み立てるときは対応するタグの手順を使う。 macOSとDebianのarm64で正規tarから組み立てを再現し、SHA-256を欠く旧形式の応答や一致しない応答では出力ディレクトリが作られないことを確認した。 [完全・不足・追加tarの試験](../benchmarks/native/test_application_handoff.py)

Cargoのターゲットはそれぞれ `aarch64-apple-darwin` と `aarch64-unknown-linux-gnu`。配布するターゲットだけを指定する。組み立てはタグのソース、ターゲット別の添付、`SHA256SUMS` を一式にする。同じファイルシステムの一時領域で全点を照合して閉じ、完成したディレクトリを未作成の出力先へ一度に移す。依存や生成に失敗したときは同じ出力先で再試行できる。出力先の親ディレクトリは利用者が管理する。

```sh
python3 tools/package_preview.py "$mizume_source" "$new_output" \
  --macos-arm64 "$verified_macos_payload" \
  --linux-arm64 "$verified_linux_payload"
```

実行ファイルの作成と検証、タグ付け、公開は別の操作で行う。組み立て後は、展開した添付の各アプリをローカル入力で単独実行し、ソース添付から同じアプリを再発行できることも確認する。 [組み立てコード](../tools/package_preview.py)

## 配布物の確認

ターゲット別のCargo依存と通知を照合する。配布コミットと実際に配布するバイナリで、各対象のビルド、CLI・MCP、デモを確認する。検証したコミットに注釈付きタグを付け、成果物と SHA-256、互換性の範囲と制約を含むリリースノートを公開する。Git 履歴を参照するデモでは、承認版まで取得する手順を示す。
