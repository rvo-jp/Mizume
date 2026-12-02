# 承認した二つの大きなソース配布物を比較する
<!-- authority: agent -->

Kitwareが配布するCMake 3.31.8と3.31.9のソース添付を使った。各版の公開チェックサム一覧と添付を照合した。圧縮サイズは11,713,806と11,714,375バイト、展開サイズは各75,909,120バイト。各版に通常ファイル26,229件とディレクトリ2,486件がある。v0.6.0に同梱された `release-diff` は終了値65で拒否し、以前の報告を保った。 [CMake 3.31.8](https://github.com/Kitware/CMake/releases/tag/v3.31.8)・[CMake 3.31.9](https://github.com/Kitware/CMake/releases/tag/v3.31.9)・[現行版の入力上限](../../apps/release-diff/README.md#入力の範囲)

## 承認と展開の順序を保つ

添付を一度開き、最大32 KiBずつSPGで読み取る。同じバイトをSHA-256と私有の圧縮一時ファイルに渡す。元の入力を閉じ、承認値と一致した一時ファイルだけをzlibで展開する。既存のtar検査、メンバーのハッシュ、比較、報告の保存を再利用した。共通のtarヘッダー検査に件数上限を指定できるようにし、既存の `tar-manifest` は8,192件の入口を使う。処理系全体のバッファ上限は現行の8 MiBで成立した。

各版の上限は、圧縮32 MiB、展開とtarの累積読取りが各128 MiB、32,768メンバー、比較用一覧が4 MiBから64バイトを引いた量。最終報告は5 MiBまで。圧縮と展開の一時ファイルが同時に存在する間は、版ごとに最大160 MiBを要する。CMakeの入力から算出した二つの一時ファイルの合計は各約83.6 MiB。入力は処理中に内容を維持する通常ファイルを想定する。 [ビルドと利用条件](https://github.com/rvo-jp/Mizume/blob/eb86c9761dbc61865eaaabd7e4e367f873e4a2ac/apps/release-diff/README.md)

## 照合と費用

macOS arm64とDebian arm64で、独立したtar読取りが求めた11件の内容変更と同じ779バイトの報告を生成した。既存のMizume 0.3.0から0.4.0の添付にも同じ報告を生成した。既存の独立検査10件に加え、新しい15条件では圧縮・展開・累積読取り・メンバー数・一覧・報告の上限、次の読み取り窓にある末尾、CRC、承認値、一時領域への書込み失敗を照合した。通常の発行で `release-diff` の5条件、既存 `tar-manifest` の14条件を両環境で確認した。

| 入力と環境 | 公開v0.6.0 | Mizume試作 | Rust対照 |
| --- | ---: | ---: | ---: |
| CMake二版、macOS arm64 | 拒否 | 503.96 ms | 426.65 ms |
| CMake二版、Debian arm64 | 拒否 | 442.06 ms | 340.80 ms |
| Mizume二版、macOS arm64 | 152.96 ms | 160.61 ms | 127.51 ms |
| Mizume二版、Debian arm64 | 144.63 ms | 145.57 ms | 103.45 ms |

経過時間の中央値。準備1回の後に、同じ入力と報告のSHA-256を使い、実行順を替えて各7回測った。Rust対照は `tar` 0.4.46、`flate2` 1.1.11のzlib-rs、`sha2` 0.11.3を使う。両方式は承認した圧縮ファイルを一時領域に保持してから展開する。測定したのは同じ入力で同じ報告を作る費用。境界試験の結果はMizume試作の範囲を示す。 [環境、実行ファイルのSHA-256、各試行](../measurements/large-release-archives/results.json)

## 提供方法

試作をコミットで固定した公開研究ソースとして提供する。既存の `release-diff` で承認した読取り上限を8 MiBから32 MiBへ緩める対照では、保存例5件は通ったが、発行は `release_preservation_failed` で止まり、旧SPGを維持した。大容量向けの通常配布は、別の利用者や工程で継続需要が確認でき、従来入口の資源上限を保てる場合に判定する。 [公開研究ソース](https://github.com/rvo-jp/Mizume/tree/eb86c9761dbc61865eaaabd7e4e367f873e4a2ac)・[読取り上限の保持条件](../PROTOCOL.md#読み取り上限を実行入口で指定する)

通常配布のv0.7.0と同じ入力保護を大容量向けにも加えた。四つの入力を照合し、報告先に親ディレクトリの別名を経由した承認済みCMakeアーカイブを指定すると、終了値65で元のバイトを維持した。macOSとDebianのarm64で、発行条件6件、大容量の境界15件、入力の保護11件と実データの11差分を確認した。上の性能表は入力保護を加える前のコミットで測った。 [入力保護を含む固定ソース](https://github.com/rvo-jp/Mizume/tree/72dfa74c8d1a01e71654b35e3e1465e19c01663c)


## 展開ファイルを作らずに比較する

実行を追跡したCMake二版では、tarの読取り55,017回ずつが前進し、最後のゼロヘッダーだけを512バイト重ねて読んだ。承認した圧縮一時ファイルを残し、32 KiBの窓で展開しながら同じSPGのtar規則を実行した。gzip末尾の長さは作業中の境界に使い、CRC・長さの一致、単一メンバーの終了、圧縮バイト全体の消費とクローズを確認してから報告を確定する。

CMake一版あたりの最大一時ファイル量は、圧縮と展開の計約87.6 MBから約11.7 MBになった。各一時ファイルを16 MiBに制限すると、展開ファイルを作る版は保存に失敗し、前進読取りのMizumeとRustは両方とも同じ779バイトの報告を出した。新方式の21境界条件と入力保護11件を両実装で照合した。長さ欄の書換え、次窓の余分なバイト、終了位置の折返し、索引が先に上限へ達する入力の遅いCRC違反も含む。

| arm64の実行環境 | Mizume 展開ファイルあり | Mizume 前進読取り | Rust 展開ファイルあり | Rust 前進読取り |
| --- | ---: | ---: | ---: | ---: |
| macOS | 496.8 ms | 377.2 ms | 416.5 ms | 298.2 ms |
| Debian | 504.9 ms | 455.6 ms | 354.5 ms | 348.7 ms |

同じ入力を各方式で7回、実行順を交替して測った経過時間の中央値。Rustでも同じ一時ファイル制約を満たせた。Rustのファイルは標準の解放で閉じ、Mizumeはクローズの成否まで確定条件にする。通常配布の資源上限と調整する費用を考え、この方式は利用条件を揃えた研究ソースとして提供する。 [固定ソース](https://github.com/rvo-jp/Mizume/tree/1b2e889c789a14c1a13de5f8047c9e69db6caf20)・[読取り、採点、実行時間](../measurements/large-release-archives/forward-only.json)

## 通常と大容量を同じ構造から発行する

通常の8 MiB・64 MiB・8,192件と、その索引バッファ・配列の設定を保った一つのコンポーネントから、通常と大容量の実行ファイルを発行した。大容量側は、圧縮、展開、件数、索引容量を指定した構造編集を別のSPGに適用する。通常版を承認済み基準に指定した発行では、同じ変更をKernelが拒否し、通常版のSPGと成果物を保持した。

macOSとDebianのarm64と、Rosetta・QEMUで動くx86_64で、両版の発行条件を6件ずつ確認した。通常版の独立採点13件と入力保護11件も通った。大容量版が出したCMakeの差分11件とGit 2.52.0から2.52.1への差分96件は、全環境で独立したtar読取りの結果とバイト単位で一致した。Git二版は、kernel.orgの署名付きチェックサム一覧と開発者のtar署名を検証した。Git二版でも16 MiBの一時ファイル上限で同じ報告を得た。 [固定ソースと発行手順](https://github.com/rvo-jp/Mizume/blob/dcb659f60d9d7073b17c2cb0af6b336807a26931/apps/release-diff/README.md)・[環境・署名・結果](https://github.com/rvo-jp/Mizume/blob/dcb659f60d9d7073b17c2cb0af6b336807a26931/docs/measurements/large-release-archives/bounded-profiles.json)

公開v0.7.0のSPGを承認基準にし、別に組み立てた通常版をそのまま使うと、入口と読み取り条件のIDが別のノードに割り当てられているため `release_preservation_needs_review` になった。旧版の実行例6件は候補で未検査だった。この反例を受け、公開版SPGの入口と条件を保持する構造編集を検証した。結果を[通常入口の前進展開](#開発版の通常入口で前進展開を使う)に記す。 [コンポーネントの由来と保持条件](COMPONENT_HISTORY.md#組み立て時の対応表を使う)

共有tarモジュールに件数上限を取る入口を追加した。既存の `source_tar_member` は8,192件を使う。既存SPGから `update_module` で改訂すると、macOSとDebianのarm64で旧公開関数4件の署名とID、`release-diff` の旧6例と `tar-manifest` の旧15例、両アプリの読取り条件を保持した。版のハッシュが異なるモジュールは拒否した。新規組み立ても、38アプリすべての発行条件554件を通した。 [二つのアプリのモジュール更新記録](../measurements/large-release-archives/source-tar-module-update.json)

### 開発版の通常入口で前進展開を使う

公開v0.7.0のSPGから、モジュール更新を含む240件の構造編集を一回の発行操作で適用した。入口3028と保持要求7件は同じIDを維持した。macOS・GNU/Linuxのarm64とx86_64で旧例6件と読取り条件1件に合格した。承認を維持したまま上限を緩める発行は拒否し、確定SPGと成果物を保持した。 [公開SPGからの再現と測定](https://github.com/rvo-jp/Mizume/blob/32767a61ba99305c66c7232689bf2296959ea464/docs/studies/LARGE_RELEASE_ARCHIVES.md#公開spgから改訂する手順)

通常の上限を保ち、展開ファイルを作らない方式を開発版に採用した。公開Mizume二版の比較では、各25 MB前後を展開する代わりに、各約5.6 MBの承認済み圧縮バイトを一時ファイルに保持した。一ファイル8 MiBの書き込み制約で公開v0.7.0は以前の報告を保って失敗し、前進展開版は1,764バイトの同じ報告を生成した。同じ実データを実行順を替えて計7回ずつ測った中央値は、macOS arm64で156.9 msから134.6 ms、Debian arm64で150.2 msから134.1 msに変わった。 [実データと測定値](https://github.com/rvo-jp/Mizume/blob/32767a61ba99305c66c7232689bf2296959ea464/docs/measurements/large-release-archives/public-upgrade.json)

GNU/Linux arm64の配布用CアーカイブはDebian 12.15で二回生成し、同じ承認SHA-256を得た。このアーカイブを使った改訂版は `GLIBC_2.34` までを要求し、同一バイトでDebian 12.15と13.7の両方の採点を通った。tarの全バイトを読み終えた後のCRC破損も、比較結果を確定する前に検出した。通常の圧縮上限と索引上限を越えたときは、終了値と旧報告の保持に加えて機械可読の診断を返す。 [Debian用アーカイブと各環境の採点](../measurements/large-release-archives/ordinary-forward-bookworm.json)

### 公開v0.10.0から別の大容量版を再現する

公開添付を取得し、macOSとDebian 12のarm64で通常版を発行した。同じ通常SPGに入口3030と七つの保持要求を確認し、実行ファイルは環境ごとに同梱品とバイト単位で一致した。そのSPGのコピーに九操作を適用し、別の `release-diff-large` を初めて発行した。通常版の承認を基準に同じ上限緩和を試すと `release_preservation_failed` で止まり、確定済みSPGを維持した。

両環境で大容量の境界21件と入力保護11件を照合した。CMake 3.31.8/9は変更11件、Git 2.52.0/1は追加5件・変更91件で、報告のバイトが独立したtar読取りと一致した。各ファイル16 MiBの制限下でも両入力組の報告は一致した。通常の配布経路は8 MiBの圧縮上限を維持し、大容量を必要とする工程には固定したソースで発行する手順を提供する。 [固定ソースと手順](https://github.com/rvo-jp/Mizume/blob/7cc2a838f4a4595216a1f88a95fba2cee0403160/apps/release-diff/README.md#承認を分けて大容量版を発行する試作)・[両環境の照合値](https://github.com/rvo-jp/Mizume/blob/7cc2a838f4a4595216a1f88a95fba2cee0403160/docs/measurements/large-release-archives/current-preview-profiles.json)

## 展開済みのファイルを利用側で照合する

CMake 3.31.8と3.31.9の承認済みソースから、`Help/` にある相対名・長さ・内容SHA-256を一覧にした。独立にシステムtarで展開した両版から一覧を再構成し、各2,316件、計7,227,462バイトが一致した。試作ではプログラムの構造で一覧の承認、解析、長さとハッシュの判定を行い、OS別に承認したCアダプターから読取り用のFDを借りる。Linuxの新版で、一覧の各葉に対応する `openat2` が2,316回だった。 [アプリと再現手順](https://github.com/rvo-jp/Mizume/tree/4a717ea55cb8ea373cdd851b989bcdc00e8a8eb7/apps/tree-content-audit)・[入力と報告の照合値](../measurements/large-release-archives/rooted-file-audit.json)

照合本体は成功時だけ標準出力へ報告する。名前付き出力を本体に任せた最初の試作では、照合した葉を宛先に指定すると合格直後に置換できた。別の補助コマンドは入力の外にある親をFDで確認し、そのFDから一時ファイルを作成して置換する。入力・一覧・本体との別名、部分書込み、古い報告を保持する条件を検査した。安定した名前空間を前提とする。両arm64で本体の境界40件、名前付き保存12件、投影の上限2件を確認した。 [保存の利用条件](https://github.com/rvo-jp/Mizume/tree/4a717ea55cb8ea373cdd851b989bcdc00e8a8eb7/apps/tree-content-audit#名前付きの報告を保存する)

同じディレクトリ相対解決、読取り上限、SHA-256命令と標準出力を使うRust対照と二版で各21対を比較した。経過時間の対ごとの中央値はmacOSでRustの1.04倍、Debian仮想マシンで1.13〜1.17倍だった。範囲にはCLIの起動、一覧と葉の読取り、ハッシュ、報告を含む。準備と名前付き保存は別工程。試作の葉の制約は承認したC境界が担当する。今後は領域の読取りを構造に表し、承認された根を迂回する改訂や無関係なパスの読取りを、保持条件で拒否できるかを試す。 [対照の実装](https://github.com/rvo-jp/Mizume/tree/4a717ea55cb8ea373cdd851b989bcdc00e8a8eb7/benchmarks/files/rooted_release/control)

### 根の寿命と読取り先を構造に保存する

開発版の `tree-content-audit` は `with_directory_input` で根を借り、その範囲内だけで `byte_buffer.relative` による読取りを許す。用途ごとのOS別Cアーカイブが不要になった。照合一覧の通常読取りと根の相対読取りを別の作用として保存するため、同じ引数を使った通常読取りへの置換や、別引数に根を替える改訂をKernelが拒否する。 [アプリの利用条件](../../apps/tree-content-audit/README.md)・[相対読取りの仕様](../PROTOCOL.md#指定された根から相対名で読む)

CMake二版の計4,632件について、先行試作と同じ報告をmacOS・GNU/Linuxのarm64と、Rosetta・QEMU上のx86_64で得た。両arm64で本体40件、名前付き保存12件、一覧作成の上限2件を照合し、通常発行の成功とルート配下の変更検出を含む保持条件5件も通した。既存42アプリのSPGと実行ファイルは、両arm64の同じ環境内で従来とバイト単位で一致した。 [再現用ツリーと照合値](../measurements/large-release-archives/scoped-directory-input.json)

### 照合したバイトを次の工程へ渡す

研究版では、各ファイルを照合したときのバッファからUSTARを組み立て、根を閉じて全件合格した後に出力した。両arm64でCMake二版の各2,316件に加え、v0.13.0を使って生成した駅構内経路、地図二枚、属性一覧、版間差分の五成果物をまとめた。いずれもシステムtarとPythonの独立読取りが一覧の順序・長さ・ハッシュに一致した。Linuxで読取り後に同じ名前を別の内容へ置換した試験では、同梱したバイトは承認値と一致し、後から置換済みの名前で照合する処理は失敗した。

試作の上限は相対名100バイトとアーカイブ全体8 MiB。終端近くで内容が合わない場合や、ヘッダーと詰め物を含めて8 MiBを越える場合は、送信前に拒否した。受け取る側は成功した終了値と共に受理する。この工程の継続需要が確認できるまで、独立した研究ブランチに保つ。現行の標準配布物は独立した照合報告を返す。 [固定ソースと再現試験](https://github.com/rvo-jp/Mizume/tree/1629f43b5e8abd8aecb86d3b402768d68e1430e9/benchmarks/files/rooted_release)・[照合値と利用条件](../measurements/large-release-archives/verified-tree-bundle.json)
