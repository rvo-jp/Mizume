# PCM WAVEの区間と読み取り境界
<!-- authority: agent -->

RIFF/WAVEで、可変長の読み取りを画像以外に適用する。RIFFは外側に総長、内側に各チャンクの長さと奇数長のパディングを持つ。PNGのCRCが性能を支配したため、ここでは音声サンプルを解釈せずに捨て、区間処理の構造と費用を直接測る。 [RIFFの配置](https://learn.microsoft.com/en-us/windows/win32/xaudio2/resource-interchange-file-format--riff-)・[PCMのフィールド](https://tech.ebu.ch/docs/tech/tech3285.pdf)

初期の対象はリトルエンディアンのRIFF/WAVEで、整数PCM、1個の `fmt ` に続く1個の `data`。チャンネル、レート、8・16・24・32ビット、ブロック幅、バイトレートを照合する。トップレベルの他のチャンクは読み捨てる。RIFF内のチャンク範囲、必要なゼロのパディング、宣言した終端とEOFの一致を検査する。1 GiBまで。RF64、RIFX、WAVE_FORMAT_EXTENSIBLE、圧縮音声、LIST内部の解釈は対象外。

標準入力では指定した全バイトが届いたことを確認する。通常ファイルでメタデータだけが必要な場合は、seekが使える既存実装に利点があるため、ストリーム走査の比較と区別する。音声の検査条件を保ったまま位置の保持と端数処理を減らせるか、バイト畳み込みと論理幅の指定を同じ規則で比較する。小さい実サンプルはCPythonの固定版、拡大試験は同じサンプルのPCMを繰り返して正しい長さにしたものを使う。 [音声試験データ](https://github.com/python/cpython/tree/ebf955df7a89ed0c7968f79faec1de49f61ed7cb/Lib/test/audiodata)

## 結果と採用の根拠

可変長版では、ヘッダーの途中位置と4バイト整数を組み立てる一時値を処理系に移した。所有する状態は17項目から12項目。バイト畳み込み版794ノード、固定ブロックで大きなペイロードを一括して飛ばす対照828ノードに対し、可変長版は614ノードだった。固定ブロックの対照から約26%減った。同じ25条件を名前付きファイルと標準入力で反復し、7バイトの物理窓で論理的な区切りを維持した。宣言された終端の後に1バイト送ってパイプを開いたままにした場合も、可変長版はEOFを待たずに拒否できた。

CPythonの整数PCMの4種を読み、各3,307フレームと一致した。拡張PCMの1件は対象外の診断になった。NASAの走行音は14,994,044バイト、3,748,500フレーム、44.1 kHz。飛行中の音声は11,613,330バイト、2,880,000フレーム、48 kHzで、40バイトの `fmt ` と `data` の後にあるチャンクも検査した。いずれも2チャンネル16ビットで、macOS arm64とDebian arm64で照合した。 [NASAの走行音](https://science.nasa.gov/resource/sounds-of-perseverance-mars-rover-driving-sol-16-90-second-highlights/)・[NASAの飛行中音声](https://science.nasa.gov/resource/in-flight-perseverance-rovers-interplanetary-sound/)

| macOS arm64、CPU中央値 | 走行音・通常ファイル | 走行音・パイプ | 飛行音・通常ファイル | 飛行音・パイプ |
| --- | ---: | ---: | ---: | ---: |
| Mizume、1バイトずつ | 27.66 ms | 26.58 ms | 21.45 ms | 20.95 ms |
| Mizume、固定ブロックと一括読み捨て | 4.36 ms | 4.94 ms | 3.80 ms | 4.48 ms |
| Mizume、次の幅を要求する | 4.44 ms | 5.48 ms | 3.96 ms | 4.79 ms |
| Rust、同じ順次読取り | 4.56 ms | 5.19 ms | 3.98 ms | 4.69 ms |
| Rust、通常ファイルのシーク | 2.95 ms | — | 2.90 ms | — |

ウォームアップ後、実行順を交替して各9回測定した。パイプでは別プロセスが元ファイルを読み、表は受け取り側だけのCPU。可変長版は固定窓の対照よりパイプで約7〜11%のCPU時間が増え、Rustの順次読取りには近い。シーク対照はファイル長とパディングを確認して読む必要のないペイロードを飛ばすため、順次読取りと処理範囲が異なる。

PNGでは読み取りを変えてもCPU上の差が小さく、WAVEでは境界管理を簡略化する利点が確認できた。アプリの作業状態を減らし、パイプ上でも意味のある区間の完了を同じ型で受け取れることを理由に、可変長読み取りを採用する。固定幅との実装を共有しつつ、固定幅の走査はコンパイラが定数で特化できる形にした。約90 MBの既存STL保存の再試験ではCPU時間が67.17から71.22 msに増え、同条件のRust一走査は75.67 msだった。 [読み取り仕様](../PROTOCOL.md#状態に応じて次の長さを指定する)・[測定値](../measurements/wave-framing/results.json)・[各試行](../measurements/wave-framing/trials.jsonl)

## サイズ上限と移植性

Debian arm64では、同じ16ビット・48 kHz・2チャンネルのPCMで、64 MiBと1 GiBの両方を通常ファイルとパイプから処理した。1 GiBでは268,435,445フレームを数えた。宣言自体が1 GiBを超える例を `invalid_riff_size`、宣言の外に1バイト余る実ファイルを `limit_reached` で拒否した。入力は44バイトのRIFF・`fmt `・`data` ヘッダーにゼロの音声を続けた。ファイル全体を `N` バイトとし、RIFF長は `N-8`、データ長は `N-44` を指定した。

GNU timeのピークRSSはどちらのサイズも約1.09 MBで、入力増加に伴う上昇を観測しなかった。測定器の対照では、Python親に64 MiBを確保して直接子を計測すると、子が割り当てない場合も約79 MBと出た。GNU timeが起動した同じ子の値は1 MB未満で、子自身が64 MiBを確保すると約68 MBだった。 [各試行](../measurements/wave-framing/results.json)・[GTFSでの計測方法](GTFS_CALENDAR_INGEST.md#実際の取込と資源使用量)

同じ統合候補でmacOS arm64、macOS x86_64（Rosetta）、Debian arm64のそれぞれ26アプリ・372件のネイティブ保存条件を照合した。RosettaとDebianはRust 1.89.0でビルドし、ファイル読み取りと出力の関連試験31件も通過した。

macOS arm64ではRustの99件、Pythonの541件もすべて通過した。最初の全体試験では、既存の発行候補選択テストで `result_equivalence_unresolved` の期待に対し `function_example_failed` が1件発生した。同じバイナリを使ったそのテストの単独実行と、全体の再試験では再発しなかった。 [環境と試験結果](../measurements/wave-framing/results.json)

統合後は公開リポジトリの新規チェックアウトを、macOS arm64でRust 1.89.0からビルドした。26アプリ・372件の保存条件と、今回の変更に関係する4件の試験が通過した。アプリの手順から組み立てたSPGを使い、`deliver` の構造操作で断片幅を8192から4096バイトに改訂した。旧版と改訂版で18件の保存例を照合し、2件の実音声でも通常ファイルと標準入力から同じ結果を得た。

## 音声サンプルのピークも集計する

`wav-layout --mode peak` の初版は、既存のRIFF検査と同じ走査で符号付き16ビットPCMの最大振幅を集計した。音声と後続のメタデータの区別を走査状態で保持し、宣言範囲とEOFが一致した場合にだけ結果を出す。既定モードのメタデータ出力と診断は既存の検査で照合した。ヘルプに新しい選択肢を加えた。形式ヘッダーの整数を2バイトと4バイトで直接読めるようにし、途中の整数を組み立てていた18ノードを削減した。 [ネイティブCLI](../../apps/wav-layout/README.md)・[固定幅の読取り](PACKED_READS.md)

NASAの二音源で、通常ファイルとパイプの両方から走行音30,937、飛行中音声382を得た。独立したPythonのPCM読取りと、同じ厳格なRIFF条件を持つRustの順次走査が一致した。Apple M1で11回ずつ実行順を交替し、ピークモードのCPU時間中央値はMizumeが4.32〜5.91 ms、Rustが4.99〜6.69 msだった。パイプ側の総経過時間には差のほぼない組もあった。 [音源と比較の記録](../measurements/wave-peaks/results.json)

論理長1 GiB、268,435,445フレームの疎ファイルでは、最後のフレームに置いた絶対値32,768を両方式が返した。初回にMizumeを先に実行した試行の時間は約0.74秒対0.29秒だった。順番を交替してウォームアップ後に各6回測ると、経過時間中央値は約0.17秒対0.28秒、最大RSSの中央値は約1.43 MB対1.58 MBだった。この結果は疎ファイルを繰り返し読む条件の測定であり、初回との差の原因は切り分けていない。 [入出力と各試行](../measurements/wave-peaks/results.json)

ピークモードを8・16・24・32ビットの整数PCMに広げた。CPythonの固定版にある4種の音声を、7バイトの物理読取り窓で通常ファイルとパイプから読み、独立したデコーダーが読んだサンプル列と照合した。最大値は順に128、32,768、8,388,608、2,147,483,648。この時点では拡張PCMを両入力経路で拒否した。奇数長チャンクのゼロパッドがピークを高く見せる条件と、3チャンネル24ビットで断片の終端近くに最大値がある条件も別途検査した。 [実音声のSHA-256](../measurements/wave-peaks/integer-pcm.json)・[断片境界試験](../../benchmarks/files/test_wave_layout.py)

各サンプルの振幅を `size` に広げて最大値を比較する試作は、NASA走行音のPCM16を10回連結した約150 MBの入力で、16ビット専用版の23.53 msに対し35.89 msのCPU時間を要した。現行版は32ビットのまま集計し、結果だけを広げる。PCM32の振幅は上位ビットを反転して符号付きの順序で比較し、最大値を得た後で元に戻す。同じ実行順交替の10試行で現行版は23.76 ms、同じ順次走査のRust対照は29.83 ms。両方ともピークは30,937だった。Apple M1上のこの入力についての測定で、他のビット幅や短い入力の速度差は確認していない。 [各試行](../measurements/wave-peaks/integer-pcm.json)

## 実ファイルの拡張PCMを読み取る

タグ `0xfffe` では、従来の16バイトに続く24バイトだけを別の論理区間として読む。宣言された拡張長が22バイト以上で `fmt ` の範囲内にあり、PCMのサブタイプGUID全体が一致し、有効ビット数が格納幅と同じことを確認する。追加のデータは既存の区間処理で読み飛ばす。チャンネルマスクはスピーカー配置を表すため、このCLIの全チャンネル集計やフレーム数に使わない。タグ1の既存範囲と診断は維持した。 [Microsoftの型定義](https://learn.microsoft.com/en-us/windows/win32/api/mmreg/ns-mmreg-waveformatextensible)・[配置と有効ビット](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ksmedia/ns-ksmedia-waveformatextensible)

CPythonの通常版と拡張版の24ビット音声に対し、7バイトの物理窓、通常ファイルとパイプの両方で、2チャンネル、11,025 Hz、3,307フレーム、ピーク8,388,608が一致した。Pythonの独立デコーダーが取得したサンプル全体のSHA-256も両版で一致した。短い拡張、宣言長の超過、GUIDの末尾違い、有効ビット幅の相違、追加フィールドとパディングを構造操作から作成した保存例と回帰試験で照合した。 [実音声の照合](../measurements/wave-framing/extensible.json)・[仕様を独立に組み立てる試験](../../benchmarks/files/test_wave_layout.py)

## 読取りと生成の形式条件を共有する

フレーム幅とバイトレートの導出を標準モジュール `pcm_format` に移した。読取り側はファイルに書かれた値を計算結果と照合し、生成側は同じ結果をヘッダーに書く。既存のピーク集計モジュールのピンは維持した。読み手のヘッダー条件420件、書き手の形式指定294件、実音声5件のメタデータとピークの20照会で、移動前と移動後の終了値、出力、診断が一致した。書き手は発行されたファイルのSHA-256も照合した。

アプリの定義は合計1,051から1,005ノードになり、共有モジュールを加えた総数は17ノード増えた。組み立てたSPGは読み手が約3.0 kB、書き手が約2.3 kB増えた。二つの式を別々に変更してフレームやバイトレートがずれる余地を減らすために採用する。 [標準モジュール](../../stdlib/README.md#pcm_format)・[照合と容量](../measurements/wave-framing/geometry.json)

共通PCM処理を含む公開開発版 `8914ed7b` を、macOSとDebianのarm64・x86_64で検証した。各環境で同じ33アプリと470件の保存条件、WAVEの回帰試験4件、生成コードと静的アーカイブのシンボル衝突試験1件が通った。x86_64の実行にはRosettaを使い、Debianは最低Rust版1.89.0でビルドした。macOS arm64では同じ処理系のPython全566件とRust全102件が通った。公開GitHubから取得した新しいチェックアウトの処理系も同一ハッシュになり、33アプリすべてをREADMEの手順で発行でき、実行ファイルのハッシュも自動検証の成果物と一致した。 [コミット、環境とハッシュ](../measurements/native-portability/file-components/pcm-streaming.json)

6チャンネルの配置表示と生成は、同じ配置の宣言を使う形で統合した。長さが分からない入力は、完全なフレームで終わる場合にEOFでサイズを確定する。 [配置の改訂](BINARY_LAYOUT.md#公開版からの配置の改訂)・[長さ未定の生成](BINARY_LAYOUT.md#長さ未定の生成を組み込む)

## 再現

[対照の実装を保存した研究ブランチ](https://github.com/rvo-jp/Mizume/tree/4da490cf)で `benchmarks/files/projection_rust/Cargo.toml` の `wav-layout-rust` をリリースビルドし、同じ研究ブランチのリポジトリ直下から比較コマンドを実行する。統合後の動作を再現するには、公開検証済みの `ea7d0406` から別に処理系をビルドし、`--binary` にその絶対パスを渡す。採用前の性能測定に使った版は `1a6ce4a3` の実装に対応する。CPythonの音声ファイルとNASAの入力は [測定値](../measurements/wave-framing/results.json) にある取得先とSHA-256で照合する。

```sh
python3 -m benchmarks.files.wave_framing \
  --binary "$mizume" --rust "$wave_rust" \
  --byte-revision 44b56bd8 --fixed-revision 16f26b56 --suite "$cpython_audio" \
  --input "$rover" 7a6642b722a031dbf5e273740dca081dea0ff2727d911c291472f28bb522400c \
  --input "$flight" 30a067599bbdb31ce689d884e1ca6980e151780583d2ec323723473ee38ae31b \
  --rounds 9
```
