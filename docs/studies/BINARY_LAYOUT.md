# バイナリの固定領域と読み終えてから決まる値
<!-- authority: agent -->

Research B の課題は、バイナリ形式の実装に必要な幅、バイト順、位置、出力の確定時点を処理系が検査できる情報として表すこと。音声の波形を保存する WAVE と、交通データの表を格納する ZIP を使い、手続きで書いた構築と宣言から構築する試作を同じ外部の読取器で検証した。現行の `wav-wrap` は入力長を指定でき、EOFでも確定できる。`zip-store` は末尾にCRCと長さを記録する。先行試作と採用版の照合を以下に記録する。 [現行の WAVE 処理](WAVE_FRAMING.md)・[現行のZIP生成](../../apps/zip-store/README.md)

## 固定領域の構築

`pack_bytes` の試作では、初期バイト列と、そこに書く値の位置・幅・バイト順を同じノードに置く。フィールドのバイト範囲の重複は型検査で拒否する。出力ビューの長さまたは値が幅に収まらなければ、パック操作自身は書き込まない。値を求める式に既に発生した副作用はこの保証の範囲外になる。

| 同じ出力を得る対象 | 整数を書き込む手続き | 型付きで配置する試作 |
| --- | ---: | ---: |
| WAVE のコンポーネント | 262 ノード、21,748 B | 171 ノード、17,345 B |
| 長さとCRCを指定するZIPのコンポーネント | 217 ノード、16,616 B | 124 ノード、12,346 B |

WAVE は NASA の二音源と CPython の8ビット・拡張24ビットPCMを通常ファイルとパイプから読み、同一の出力と復号結果を得た。サンプルレートを書き込む位置を24から23に変えると、手続き版は構造編集が通り、発行に使う保存条件を厳格検証すると6件失敗した。型付き版では重複を `apply` で拒否し、保存したSPGは元のバイト列を保った。空いた範囲への変更や仕様に照らして誤った値の検出には、引き続き独立した検査を使う。 [設計と比較コード](https://github.com/rvo-jp/Mizume/tree/ef5ce5ce)・[WAVEの入力と照合](../measurements/binary-layout/layouts.json)・[CPython音声データ](https://github.com/python/cpython/tree/ebf955df7a89ed0c7968f79faec1de49f61ed7cb/Lib/test/audiodata)

ZIP は実際のベルリン・ブランデンブルク交通連合（VBB）の運行日例外表1,245,392 Bを非圧縮で一件格納した。入力方式ごとに独立した出力先を使い、Pythonの `zipfile` でCRCと格納データを読み、別に組み立てた期待ZIPと全バイトを照合した。長さやCRCを指定する版では、内容を変えた入力や不足・超過のある入力で既存の出力を維持した。 [入力](https://vbb-gtfs.jannisr.de/2025-05-21/calendar_dates.csv)・[ZIPのレコード配置](https://pkware.cachefly.net/webdocs/casestudies/APPNOTE.TXT)・[比較結果](../measurements/binary-layout/layouts.json)

## EOFで確定する長さとCRC

未知長のPCMは途中で長さを決められない。研究版では入力を一度読み、同じディレクトリの作業ファイルに出力する。EOF後に完全なPCMフレームで終わったことを確かめて、必要なパディング、実データ長、RIFF全長を確定する。終了時の式は畳み込みの最終状態を利用する。位置の重複、出力予算、バッファの実長、値の範囲を確認し、シークや書き込みで失敗した場合も旧出力を保持する。通常終了を待つ、奇数長をパディングする、部分フレームを拒否する、前後で同じバッファを使用する試験を行った。送り手が完全なフレームの境界で停止したかどうかを識別するには、別途、外部から期待長やハッシュを受け取る必要がある。 [実装と確認手順](https://github.com/rvo-jp/Mizume/tree/1bdf7ea8/apps/wav-wrap-stream)

未知長のZIPでは、CRC、サイズ二箇所、中央ディレクトリの位置の4項目が固定86 Bの末尾を決める。バイトを個別に宣言する試作は295ノード、19,617 Bだった。終端状態から固定領域の4項目を一括して設定する試作では97ノード、10,034 Bになった。入力長を指定した版を含め、上記の公開データから作ったZIPの出力ハッシュはすべて一致した。CRCは受け取ったデータから計算し、運行表の内容に関する規則はこの実験に含めていない。 [生成と検査のコード](https://github.com/rvo-jp/Mizume/blob/dbe1334d/benchmarks/files/binary_pack_zip_stream.py)・[各方式の結果](../measurements/binary-layout/layouts.json)

ZIPはデータ記述子を選ぶと、先頭のCRCとサイズをゼロのまま書き、EOF後に確定した値を末尾へ出せる。追加は16 Bで、同じ1,245,392 Bの入力を復号できた。Debian arm64でパイプ入力を与え、作業出力への `lseek` は先頭更新型が1回、データ記述子型が0回だった。どちらも検査後に名前付きファイルへ配置する。作業出力へのシークにI/Oエラーを注入すると、先頭更新型は終了値74で旧出力を保ち、データ記述子型は正常に完了した。長さ未知の入力を一走査でWAVEにする今回の経路では先頭の更新が要り、ZIPでは末尾だけを確定できた。 [ZIP仕様 §4.3.9](https://pkware.cachefly.net/webdocs/casestudies/APPNOTE.TXT)・[ハッシュと呼出回数](../measurements/binary-layout/layouts.json)

### Rustとの実行比較

計測は、上限付きで一時ファイルにPCMを貯めて二回走査するRust、一時出力の先頭だけを最後に更新するRust、同じ更新を構造で表すMizumeの三方式で行った。転送ブロックを32 KiBに揃え、試行の順序を交替し、毎回独立した復号とバイト照合を行った。入力はNASAの二音源のサンプル部分。大入力は走行音のサンプルを10回連結した149,940,000 Bとした。親の検査処理とパイプの送り手のCPU時間は除く。 [NASA走行音](https://science.nasa.gov/resource/sounds-of-perseverance-mars-rover-driving-sol-16-90-second-highlights/)・[NASA飛行中音声](https://science.nasa.gov/resource/in-flight-perseverance-rovers-interplanetary-sound/)・[比較ドライバー](https://github.com/rvo-jp/Mizume/blob/ef68571d/benchmarks/files/wav_unknown_length.py)

| 149,940,000 BのCPU時間中央値 | Rust、二走査 | Rust、先頭更新 | Mizume、先頭更新 |
| --- | ---: | ---: | ---: |
| macOS arm64、各9回 | 141.81 ms | 68.19 ms | 71.09 ms |
| Debian arm64 VM、各7回 | 177.69 ms | 101.39 ms | 120.78 ms |

二走査から一走査への変更でCPU時間が減った。同じ方式の比較では、MizumeのCPU時間はこの大入力でmacOS約4%、Debian VM約19%多かった。Debian VMの経過時間は逆の順序になった。この測定には実行環境ごとのI/O待ちが含まれる。各試行では既存の試行出力を測定前に除き、全バイトを照合した。 [各試行と成果物のハッシュ](../measurements/binary-layout/unknown-length.json)

## 同じ固定領域の読取りと生成

WAVEの `fmt ` 共通16 Bは、6項目の順序と整数幅から位置を計算し、読取りの `view_word` と生成の `pack_bytes` を一つの宣言から作った。NASAの二音源とCPythonの二音源を、通常PCMと全ビット有効な拡張PCMにそれぞれ再構成した。ファイルとパイプの出力計16件で別実装の期待バイト列とCPythonの復号結果が一致し、ピークをサンプルから独立に再計算しても一致した。既存読取り28件、各書込み7件の保存条件が通った。試作は研究ドライバーが固定IDを参照して生成した。製品の正本は現行のSPGコンポーネントにある。拡張PCMの拡張長、GUID、パディング、終端の長さ更新は固定部の外で定義した。任意のスピーカー割当てや元ファイル固有の補助チャンクの再現は今回の対象外。 [生成コード](https://github.com/rvo-jp/Mizume/blob/df3a6498/benchmarks/files/wave_shared_layout.py)・[WAVEFORMATEXTENSIBLEの定義](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ksmedia/ns-ksmedia-waveformatextensible)・[結果](../measurements/binary-layout/layouts.json)

同じ32ビット幅のサンプルレートとバイトレートを宣言で入れ替えると、読取り・生成の両方に誤りが伝わる。独立した条件で読取り18件、生成2件が失敗し、どちらもグラフや実行ファイルを発行しなかった。幅や位置の構造検査と、外部仕様に対する受け入れ検査は両方必要になる。Rustの `binrw` でも同じ16 Bの読取りと生成を一つの構造体宣言で行い、全入力で一致した。この対照は固定領域だけを扱う。 [Rustの対照](https://github.com/rvo-jp/Mizume/tree/df3a6498/benchmarks/files/wave_layout_rust)・[binrwの公式文書](https://docs.rs/binrw/0.15.2/binrw/docs/attribute/index.html)

## 6チャンネルの配置を明示する

6チャンネルの配置を実ファイルで確認した。Jensignの6チャンネル、96 kHz、24ビット、480,000フレームの入力で、現行 `wav-layout` のピークは独立計算と一致した。既定の出力はマスクの異なる配置や不一致を区別せず、`wav-wrap` の6チャンネル出力は既存のモノラル・ステレオの条件で拒否された。[入力の作成者による説明](https://www.jensign.com/multichannel/multichannelformat.html)・[測定した既存動作](../measurements/binary-layout/layouts.json)

6チャンネル出力の試作は、既存の列挙型で `rear`（マスク `0x3f`）と `side`（`0x60f`）を表し、利用者に `--layout` の指定を求める。実音源の8,640,000 BのPCMを、両配置について通常ファイルとパイプから生成できた。マスクの位置・値、メタデータ、全サンプルを独立に照合した。発行条件6件では、配置の省略や未知の指定、6チャンネル条件の違反、端数フレームを拒否して旧出力が残ることも確認した。入力の補助 `fact` チャンクは再生成せず、同じサンプルの順序で指定されたマスクを書く。 [実装](https://github.com/rvo-jp/Mizume/blob/ce1318c8/benchmarks/files/wave_multichannel.py)・[出力ハッシュ](../measurements/binary-layout/layouts.json)

同じ配置コードと拡張領域のバイト位置から、研究版の読取りを生成した。`--mode speakers` は `rear`、`side` のどちらかをJSONで返す。旧形式、対応する配置を持たない入力、6チャンネル以外の入力は `unspecified` を返し、破損時の診断は既存の処理に従う。元の音源と生成したファイル・パイプの両配置を照合した。既存の保存条件28件のうちヘルプだけを新モードに合わせて改訂し、新たな5件を含む33件を通した。元の音源では既定のレイアウトとピークを独立な期待値とも照合した。 [読み書きの結果](../measurements/binary-layout/layouts.json)

配置コードだけを入れ替えると、読み書きそれぞれの独立した保存条件2件で発行が止まった。次に、コードと候補側の期待バイトをいっしょに入れ替えた。候補固有の試験を満たす状態で、実験内の旧版を発行側の `preserve_from` に固定すると、Kernelは旧2例の回帰を検出し、元のSPGと実行ファイルを保った。方針を外すと同じ候補が通り、実際に `rear` 指定で `side` のマスクが出た。 [発行方針](../PROTOCOL.md#発行に使う承認を環境で固定する)・[対照結果](../measurements/binary-layout/layouts.json)

macOSのx86_64実行でも、未知長のZIPと6チャンネルWAVEの出力ハッシュがarm64と一致した。WAVEの終端検査と固定バイト列のパック操作の回帰試験3件が通った。読取りと生成の両方で配置の入替えを拒否し、旧版に対する回帰2件を再現した。 [Rosettaでの照合](../measurements/binary-layout/layouts.json)

## 公開版からの配置の改訂

v0.2.0で発行した二つのSPGを起点に、配置を表示する `wav-layout` と、6チャンネルを書き出す `wav-wrap` を改訂した。後方・側方の数値マスクと6チャンネル判定は、一つの標準モジュールを両アプリから参照する。読取りと生成のバイト位置は各ファイル処理で保持する。生成は従来のモノラル・ステレオを維持し、明示した配置でのみ6チャンネルの拡張PCMを作る。 [表示](../../apps/wav-layout/README.md)・[生成](../../apps/wav-wrap/README.md)・[共通宣言](../../stdlib/README.md#wave_speakers)

旧版と追加・改訂を認める条件を、実装の編集に先立って別のGit保存版へ固定した。運用上の診断とファイルの保護条件を維持し、使用法だけに新しい選択肢を加えた。旧条件と実行入口のIDを引き継いで発行し、新規組み立てでも同じ条件を満たした。

| アプリ | 引き継いだ旧実行例 | 変更した使用法 | 追加した実行例 | 発行時の実行例 |
| --- | ---: | ---: | ---: | ---: |
| `wav-layout` | 27 | 1 | 10 | 38 |
| `wav-wrap` | 12 | 2 | 9 | 23 |

両方で旧版の静的な入出力規則も維持した。プランを適用しただけの版、配置を入れ替えた版、候補の期待値まで同時に入れ替えた版を拒否し、既存のSPGとバイナリを保持した。最後の版は候補内の例に整合していたが、固定した発行計画と一致しなかった。共有モジュール自体のマスクを変えようとすると、既存の公開型の値を変更するため、両アプリで `update_module` が `module_api_changed` を返した。 [固定した計画と編集操作](https://github.com/rvo-jp/Mizume/tree/fcf6f0e57b772fb1689c2f3ff050d9923d4195f9/benchmarks/files/wave_release)・[実行記録](../measurements/binary-layout/production-wave.json)

実録音の8,640,000バイトのPCMをファイルとパイプから読み、出力を独立計算したヘッダーと全バイトで比較した。macOSの音声ツールは両配置を区別し、CPythonは元と同じサンプルを復号した。元の音源の既定の表示とピークは旧版と一致した。macOS arm64では両アプリを含む33本の489条件を検証した。 [実行記録と入力のSHA-256](../measurements/binary-layout/production-wave.json)

### Rustの共通宣言でも照合する

Rustの `binrw` で `fmt ` の共通部と拡張部を宣言し、配置と数値を一つの列挙型で管理した。Mizumeの発行計画から固定領域の期待バイトと配置を取り出して照合し、Rustも10件すべてを満たした。判別値を交換した版はコンパイルでき、読み書きの往復も2件とも通った。独立した期待値は読取り2件と生成2件の誤りを検出した。Mizumeでは対応を変える既存依存の更新を公開型の整合性検査でも拒否した。同様の条件をRustのCIに固定して検査できるため、ここで確認した分担から開発の総コスト差は判断できない。 [対照コード](https://github.com/rvo-jp/Mizume/tree/84c6550b48107b797fa47ee1b7bd862556f480e5/benchmarks/files/wave_layout_rust)・[観測記録](../measurements/binary-layout/production-wave-eof.json)

## 長さ未定の生成を組み込む

`wav-wrap auto` はPCMを一度読み、正常なEOFの後にフレーム境界、末尾のパディング、RIFFとデータの長さを確定する。名前付きのブロックコピーの先頭に、最終状態から固定幅整数を書き戻す指定を加えた。末尾は既存のバイト発行式を使う。値は一時ファイルに反映し、読取りバッファの所有や書込み先を公開しない。既知長は従来の走査を使う。ZIPの末尾で確定する方式には先頭の書き戻しが不要で、末尾だけの計算も同じ境界で指定できる。 [操作の意味](../PROTOCOL.md#eofで先頭と末尾を確定する)・[アプリの使い方](../../apps/wav-wrap/README.md)

長さ指定の版を起点に、旧実行例20件と静的な入出力規則1件を維持した。使用法を表示する3例を改訂し、追加の10例を含む33実行例を発行前に照合した。パディングを省いた候補は保存条件で拒否し、その候補に合わせて期待値を変えても独立した発行計画が拒否した。6チャンネルの実録音では、両配置とも通常ファイルとパイプの出力が長さ指定の版と全バイトで一致した。

macOS arm64では読取り、末尾の書込み、先頭へのシーク、直後の書き戻しをそれぞれ失敗させ、終了値74と既存ファイルの保持を確認した。macOSのarm64とRosettaの両方で、アプリ33本の499個の実行例を発行時に照合し、SPGのハッシュが一致した。 [再生コード](https://github.com/rvo-jp/Mizume/tree/80a2cb6e38af80a28347f6bc6e69ed0efaf3d510/benchmarks/files/wave_release)・[観測記録](../measurements/binary-layout/production-wave-eof.json)

## 先頭に戻らないZIPを発行する

`zip-store` は通常ファイルか標準入力を一度読み、非圧縮の単一メンバーを持つZIP32を生成する。閉じた入力から得たCRCとサイズをデータ記述子と中央ディレクトリに記録し、出力が完成してから宛先を置き換える。WAVEと同じ固定幅の更新を、先頭の書き戻しに加えて末尾のバッファにも適用できるようにした。名前はUTF-8の一ファイル名、出力上限は1 GiB。中央ディレクトリを使う展開器を対象とする。OpenJDKの `ZipInputStream` には非圧縮メンバーとデータ記述子の組み合わせを受け付けない入口がある。 [アプリの使い方](../../apps/zip-store/README.md)・[OpenJDKの読取り実装](https://github.com/openjdk/jdk/blob/master/src/java.base/share/classes/java/util/zip/ZipInputStream.java)

VBB Verkehrsverbund Berlin-Brandenburg GmbHの運行日例外表1,245,392バイトを、三つの名前で通常ファイルと標準入力から格納した。CPython、Info-ZIP、libarchiveで展開を照合し、独立した生成器と出力の全バイトが一致した。作業出力のシークを失敗扱いにしても生成できた。読取り、末尾領域、最後のレコードの書込みを失敗させると、それぞれ終了値74で旧出力を保った。 [配布者と表示条件](https://daten.berlin.de/datensaetze/vbb-fahrplandaten-via-gtfs)・[使用した入力と出力の識別子](../measurements/binary-layout/production-zip-forward.json)

IEEE CRCのバイト更新をPNGとZIPが共通に使う。既存のPNGコンポーネント二本は、発行済みのSPGから共通モジュールを取り込み、測定した22条件と安定IDを維持して改訂した。macOS arm64とRosettaで、アプリ34本の507条件を発行時に照合し、アプリのSPGハッシュは両環境で一致した。 [共通モジュール](../../stdlib/README.md#crc32)・[構造操作の仕様](../PROTOCOL.md#eofで先頭と末尾を確定する)

32 KiBの読取り窓と成功時の置換をそろえ、元の表を64回連結した79,705,088バイトを処理した。macOS arm64の7回のCPU時間中央値は純SPG生成298.40 ms、ホストが承認したzlibを使う生成35.02 ms、Rustの `zip` 9.0.0の生成32.14 ms。Mizumeの二方式は同じSPG・同じZIPを生成し、Rustも同じ格納内容を再現した。ファイル一件とこの環境での測定で、ビルド時間とエージェントの作業量は含めていない。 [固定した比較手順](https://github.com/rvo-jp/Mizume/tree/e185187213273656a1b61fa2497fd11aa714901e/benchmarks/files/zip_forward)・[試行別の結果](../measurements/binary-layout/production-zip-forward.json)

## 同じCRCの意味から外部依存のない実行を生成する

コンパイラは、8ビットずつ処理する式と256個の表の値がIEEE CRC-32に一致した場合に、macOS arm64ではCRC命令、x86_64では導出した8枚の表を使う。ZIPとPNGのコンポーネントは同じSPGを維持した。明示した承認済みアーカイブは引き続き選べる。実際の発行で生成した二つのヘルパーを取り出し、任意の初期値と8バイトの基底、非整列、分割、保護ページ直前の境界を両方式で498件ずつ照合した。 [生成の規則](../PROTOCOL.md#承認した静的アーカイブで-crc-32-を高速化する)・[再生と独立採点](https://github.com/rvo-jp/Mizume/tree/f267b51afad4be004b40fa1d0852a4a24e46a7c5/benchmarks/files/zip_forward)

同じ79,705,088バイトのCPU時間中央値を7回の計測から求めた。すべての出力を独立したデコーダーで確認した。各Mizume版のZIPは全バイトが一致した。 [各試行](../measurements/binary-layout/production-crc-builtin.json)

| 環境 | 従来のSPG生成 | 組み込み | 承認したzlib | Rustの `zip` |
| --- | ---: | ---: | ---: | ---: |
| macOS arm64 | 285.99 ms | 39.20 ms | 33.90 ms | 31.51 ms |
| macOS x86_64、Rosetta | 283.11 ms | 90.87 ms | 55.08 ms | 38.92 ms |

x86_64の測定はRosettaで行った。物理x86_64での速度は別に検証する対象。ここで測ったのは生成されたプログラムの実行で、エージェントの開発費用は別の評価を使う。

### GNU/Linuxで命令または表を選ぶ

GNU/Linux arm64は実行時のCPU機能を確認し、IEEE CRC命令または同じ8枚の表を使う。GNU/Linux x86_64は表を使う。Apple M1のDebian VMで同じ79,705,088バイトを7回ずつ処理した。CPU中央値は純SPG 298.73 ms、表86.12 ms、切替39.23 ms、承認したzlib 46.57 ms、Rust 30.11 ms。先行する同じ条件の走行では順に219.75、60.48、25.01、32.21、17.29 msだった。どちらの走行も切替は表の半分以下となり、処理全体ではRust対照に差が残った。Mizumeの複数経路で出したZIPは全バイト一致。libpngの試験用画像では、独立したCRC、書き出したPNGと報告の内容も一致した。

発行時のLLVMから取り出した更新を、GNU/Linux arm64のCPU機能あり・機能ビットを除いた条件と、GNU/Linux x86_64で各498件照合した。命令経路だけを変えた対照で、マスク時に表が選ばれたことも確認した。機能なしの確認は同じ機械上の対照。macOS arm64・RosettaとDebian arm64・QEMU上のx86_64で、同じ37アプリと547条件を通した。 [再現](https://github.com/rvo-jp/Mizume/tree/3a1b50fc44fc4940a9d7e81167d220d42766049d/benchmarks/files/zip_forward)・[LinuxのCPU機能](https://docs.kernel.org/arch/arm64/elf_hwcaps.html)・[測定と四環境の結果](../measurements/binary-layout/crc-linux/results.json)

## 公開済みソースtarを照合する

`tar-manifest` は通常ファイルを一度開き、512バイトのヘッダー、先頭のGitコメント、終端を範囲で読む。読み込んだ量は1,173,556バイト。元の非圧縮tarは23,951,360バイトだった。Pythonの `tarfile` と全2,269件のパス・種別・モード・サイズが一致し、libarchiveとも順序が一致した。通常ファイル1,985点のパスと実行ビットを公開タグのGitツリーと照合した。出力を確定するまでに新しい処理系の操作は必要なかった。 [ツール](../../apps/tar-manifest/README.md)・[固定した再現手順](https://github.com/rvo-jp/Mizume/tree/4aeaa7552e59c44c1298e89d001a297465b66c86/benchmarks/files/tar_manifest)

同じ正常入力、累計読取り上限と成功時の置換を使うRustの `tar` 0.4.46も、一覧と9個の保存条件に一致した。macOS arm64の7回のCPU中央値はMizume 3.55 ms、Rust 5.08 ms。両方式ともペイロードを読み切らず、gzipの解凍は計時に含めていない。macOS arm64とRosettaの両方で、35アプリの516条件を照合した。 [読み取った量と各試行](../measurements/binary-layout/source-tar-manifest.json)

### Gitのシンボリックリンクと64桁のコミットID

Git v2.52.0のソースから `git archive` で作ったtarには、旧版が拒否したシンボリックリンク `RelNotes` があった。現行版はサイズ0の種別 `2` を一覧に加える。Git本体の4,904メンバー、libzip v1.12.1の973メンバー、Mizume公開版の2,269メンバーは、Pythonとlibarchiveの読取りと一致した。Gitのパスと実行ビットは、`export-ignore` 属性に従う範囲で照合した。Git本体のサブモジュールはtar中のディレクトリに対応した。実際にSHA-256形式で作ったGitリポジトリから、64桁のコミットIDを含むtarも生成して照合した。

承認した旧SPGに構造操作を適用し、既存9例と追加5例を発行時に照合した。元の要求IDと例を維持し、ファイルの読取りと出力には既存の規則を再利用した。 [再現](https://github.com/rvo-jp/Mizume/tree/0c2303a4d623163a48b80d5930ae169cdd0c12a8/benchmarks/files/tar_git_variants)・[結果](../measurements/binary-layout/tar-git-variants/results.json)

## 公開添付物をSHA-256で確認する

`sha256-file` は、FIPS 180-4のSHA-256を標準ライブラリのSPGに定義し、既存の64バイト固定幅の読取り、局所配列、不透明な状態からネイティブ生成する。v0.3.0のソースとバイナリの公開アーカイブは、ファイル・標準入力とも公開値に一致した。7バイトの物理窓でも同じ15条件が通り、入力を閉じる前に出力しない。193バイトを許し194バイトを拒む縮小条件と、ビット長の上位32ビットを使う536,870,913バイトも照合した。macOS arm64とRosettaの双方で全36アプリの531条件が通り、各アプリのSPGが一致した。 [CLI](../../apps/sha256-file/README.md)・[FIPS 180-4 §6.2](https://nvlpubs.nist.gov/nistpubs/FIPS/NIST.FIPS.180-4.pdf)・[公開値](../RELEASE.md#v030-の公開記録)

macOS arm64でファイルを一度ずつ読み、7回のCPU時間中央値を計った。MizumeとRust対照は同じ32 KiBの読取り窓と1 GiBの上限を使い、各出力を独立に照合した。OS付属の `shasum` は実際に利用できる参照で、同じ読取り上限や出力形式を要求していない。

| ファイル | サイズ | Mizume | Rust `sha2` 0.11.0 | OS付属 `shasum` |
| --- | ---: | ---: | ---: | ---: |
| 公開ソースのgzip | 5,486,113 B | 22.33 ms | 4.76 ms | 27.90 ms |
| 公開ソースの非圧縮tar | 23,951,360 B | 91.83 ms | 14.70 ms | 84.96 ms |

正しさは確認できた。CPU時間にはRustと約4.7〜6.2倍の差があり、演算・フレーム処理・CPU命令を分けて調べる価値がある。再現には固定した枝で `verify <mizume> <配布物のディレクトリ> --wide-length` と `compare <mizume> <sha256-file-rust> <圧縮tar> <非圧縮tar>` を `python3 -m benchmarks.files.sha256.<名前>` として実行する。Rust対照は同じディレクトリの `rust/Cargo.toml` を `cargo build --locked --release` でビルドする。 [固定した構築と照合](https://github.com/rvo-jp/Mizume/tree/97708bf11fde691057464877cde25341a8dd824d/benchmarks/files/sha256)・[各試行と発行の結果](../measurements/binary-layout/sha256-file/results.json)

### SHA-256の演算と圧縮を分けて比較する

通常の発行が生成したLLVMから、SHA-256の二つの選択演算または完全な64バイトの圧縮処理だけを差し替えた。非圧縮tarのCPU中央値は、元の生成93.17 ms、整数ANDの対照80.59 ms、ARMのSHA命令を使う圧縮22.22 ms、同じ圧縮をLTOでリンクした対照22.25 ms、Rust 14.85 ms。いずれも実ファイルと267種類の入力で独立したダイジェストに一致した。

整数 `bit_and` は標準ライブラリに採用した。SHA-256の内部2関数について承認版との全入力同値性をKernelが確認し、意味を変えた負例は拒否した。変更したノードは4個、取り除いた冗長なノードは21個。ARMの圧縮置換とLTOは研究用の対照に置いた。 [固定した対照](https://github.com/rvo-jp/Mizume/tree/c20fd2a00f420ce5b1233b63835ed0377abfcae7/benchmarks/files/sha256)・[Armの命令](https://arm-software.github.io/acle/neon_intrinsics/)・[各試行](../measurements/binary-layout/sha256-native-controls/results.json)

### 承認値と一致した添付物だけを保存する

`sha256-export` は、一回の走査でハッシュの更新と作業ファイルへのコピーを行う。正常なEOF、入力・作業ファイルのクローズと承認値の一致後にだけ、名前付きの宛先へ設定する。v0.3.0の二つの添付物をファイルと標準入力から照合し、すべて元のバイトに一致した。標準入力を開いたままにすると以前の出力が残り、承認値に対応しない別の正常な添付物も以前の出力を維持して拒否した。入出力の同一パスと、非空ディレクトリへの置換失敗を照合した。

独立したRust対照も、同じ32 KiBの窓、1 GiBの上限、SHA-256の照合と成功時置換で同じ結果になった。macOS arm64で公開ソースのgzipを保存するCPU中央値はMizume 21.83 ms、Rust 6.81 ms。macOS arm64とRosettaで全37アプリの547条件を通し、同じSPGを照合した。 [使い方](../../apps/sha256-export/README.md)・[固定した再現](https://github.com/rvo-jp/Mizume/tree/4ef4ffe946b44d4b158e2e733760bddf4e40d983/benchmarks/files/sha256_export)・[結果](../measurements/binary-layout/sha256-export/results.json)

### 配布一覧から対象のSHA-256を選ぶ

研究版では、名前付きの `SHA256SUMS` から指定名と完全一致する行を一件選び、既存の照合・保存関数に渡す。持ち越すダイジェストは所有レコード、各行は処理中だけ借りる。一覧に64 KiB、バイナリに1 GiBの上限を指定し、バイナリのパスは利用者の引数から取る。通常ファイルと標準入力の上限は個別に設定する。対象行の後で構文違反や対象名の重複が見つかった場合も、出力を変更せずに終える。

macOSとGNU/Linuxのarm64で、v0.3.0の二つの公開添付物をファイルと標準入力の双方から照合し、各16の保持例に合格した。別の正常な添付物を指定すると、以前の出力を保持し、出力がない場合は作らなかった。Linuxでファイルを開くシステムコールを観測し、一致を確定した後に一度だけペイロードを開くことと、不正な一覧ではその入力を開かないことを確認した。研究版は既存コンポーネントから生成する。 [固定した再現](https://github.com/rvo-jp/Mizume/tree/98b87b831af95229527b33dc870b1de659a05026/benchmarks/files/release_manifest)・[実行結果](../measurements/binary-layout/sha256-export/manifest-selection.json)

### SHA-256の入力窓の大きさを変える

物理窓は32 KiBにそろえ、SHA更新に渡す論理窓を64バイトから32 KiBへ変えた。23,951,360バイトでランタイムからの呼出しは374,240回から731回になる。公開ソースの圧縮・非圧縮ファイル、通常ファイルと1,153バイトずつ送るパイプ、二つのCLIを照合した。各7回のCPU時間中央値の差は0.5〜1.5%。圧縮の計算量は同じで、呼出しを減らしただけの効果は小さかった。32 KiBの断片を組み立てる領域が増えるため、本体では64バイトを使う。 [固定した試作](https://github.com/rvo-jp/Mizume/tree/52a1db9df4d50cee2174d7cc0dc470392d101beb/benchmarks/files/sha_window)・[各試行](../measurements/binary-layout/sha256-file-windows/results.json)

### 同じSPGからSHA-256命令を生成する

公開添付物の照合と保存を、同じ構造から通常の発行操作でやり直した。処理系は型と圧縮処理全体を正準形と照合し、借りた64バイトの完全なブロックにだけ命令を使う。SHAの標準SPG、発行操作、外部ライブラリは従来の条件で使える。表示名を変えても命令を選び、定数を一つ変えるとSPGを生成した。任意の初期状態4,096件と境界198件で、命令経路の状態全体がSPGと一致した。GNU/Linux arm64では機能ビットを落とした実行でも同じ4,294件を照合した。 [生成の仕様](../PROTOCOL.md#sha-256の完全なブロックをarm64の命令で処理する)・[固定した再現](https://github.com/rvo-jp/Mizume/tree/278c8c158cb87f92d61e837548125fd0a32cef2a/benchmarks/files/sha256_acceleration)

公開ソースのgzip 5,486,113バイトを使い、同じ出力と入出力条件で各7回のCPU時間中央値を測った。

| 環境 | 操作 | SPGの計算 | arm64命令 | Rust対照 |
| --- | --- | ---: | ---: | ---: |
| Apple M1、macOS | SHA-256を出力 | 19.76 ms | 5.12 ms | 4.80 ms |
| Apple M1、macOS | 一致したファイルを保存 | 21.86 ms | 7.15 ms | 6.78 ms |
| Apple M1、Debian arm64 VM | SHA-256を出力 | 20.80 ms | 3.88 ms | 3.23 ms |
| Apple M1、Debian arm64 VM | 一致したファイルを保存 | 21.53 ms | 4.77 ms | 4.24 ms |

同じアプリの公開条件、実際のv0.3.0添付物、7バイトの読取り窓と536,870,913バイトの入力を確認した。Debian arm64ではSHAとCRCを同じ実行ファイルに入れ、CPU機能を照会する回数が起動時の一度であることと、機能ビットが選ぶ経路を確認した。変更後のCRCも命令と表で各498件を照合した。macOS arm64、Rosetta x86_64、Debian arm64、QEMUユーザーモードのGNU/Linux x86_64で、同じ37アプリ・547条件を発行前に照合した。 [macOSの各試行](../measurements/binary-layout/sha256-native-emission/macos.json)・[Debianの各試行](../measurements/binary-layout/sha256-native-emission/debian.json)・[発行と経路の確認](../measurements/binary-layout/sha256-native-emission/validation.json)

### tarを展開せずに各ファイルの内容を照合する

位置指定で読むtar一覧に、通常ファイルのSHA-256列を加えた。Git v2.52.0の通常ファイル4,680件、libzip v1.12.1の953件、Mizume v0.3.0の1,985件でPythonの `tarfile` とダイジェストが一致した。Gitのペイロードを一箇所変えると対象の一行だけが変わり、読取り予算を狭めると以前の一覧が残った。Apple M1でGitのtarを処理したCPU中央値はSPGの計算160.61 ms、命令を生成した版38.22 ms、Rustの `tar` と `sha2` 36.92 ms。

実験ドライバーが現行の一覧コンポーネントから内容検査版を派生する。既存一覧はヘッダー中心の5 MiBの上限、派生版はペイロードも読む64 MiBの上限を使う。二つの運用を採用するときは、一覧と内容検査の両方から同じ走査規則を使い、それぞれの上限を保証できる構成にする。 [派生と照合](https://github.com/rvo-jp/Mizume/tree/d6fb80222e97721debd837ab5b50ccfa2cda7434/benchmarks/files/tar_member_digests)・[実行と出力の記録](../measurements/binary-layout/sha256-native-emission/tar-content.json)

Gitの二つの実リリースを、tarを展開せずに比較した。v2.51.1の通常ファイル4,617件とv2.52.0の4,680件で、各ダイジェストがGitオブジェクトから計算した値と一致した。両版で3件ずつ、エクスポート時のCRLF変換をGit属性から反映した。各一覧はRust対照とも一致した。通常ファイルの追加153件、削除90件、内容変更409件は、改名検出を無効にした `git diff` が返すパス集合と一致した。 [固定した再現](https://github.com/rvo-jp/Mizume/tree/ac01eb2818f0633a7977c3b3a07157a1046575c3/benchmarks/files/tar_member_digests)・[照合記録](../measurements/binary-layout/sha256-native-emission/tar-content.json)

### 取得した公開ソース二版を照合して差分を確定する

公開v0.3.0とv0.4.0の添付物を取得し、配布版の処理系で二つの構造コンポーネントを発行した。各版で、承認済みの `SHA256SUMS` と照合した私有コピーから添付物名を選び、SHA-256が一致したgzipだけを展開した。Pythonのgzip読取りを使い、正常な終端と64 MiB以内の展開結果を確認してから、tarをディレクトリへ展開せずに通常ファイルを照合した。

macOS arm64の配布バイナリと、同じタグから別にビルドしたDebian arm64の処理系で検証した。v0.3.0の1,985ファイルとv0.4.0の2,013ファイルで、Mizumeの一覧がPython・Rustの読取りとGitオブジェクトに一致し、両環境で同じ報告が得られた。差分は28件の追加と33件の内容変更。二版ともtarの通常ファイルのモードは `0664` で、Gitとの比較にはGitが記録する実行属性を使った。二版目に別の添付物、承認と異なる一覧、終端のないgzip、展開上限を超えるファイル、重複パスを指定した5条件で、以前の報告をバイト単位で保持した。試作の差分は通常ファイルを対象とし、Pythonが工程を接続する。GitとRustは独立採点に使う。 [固定した再現](https://github.com/rvo-jp/Mizume/tree/62da6a3ce379ac5030c1ee499bc771f17cec9ecd/benchmarks/files/public_release_content)・[取得物と結果](../measurements/binary-layout/sha256-native-emission/public-release-diff.json)

### 次の比較で確かめる入出力の境界

二つの実添付物は、それぞれ既存の8 MiBバッファで保持できる。単一実行ファイルの最初の候補では、承認一覧と添付物を一度読み、所有したバイト範囲を名前の解決とSHA-256に使う。照合済みの同じバイト範囲を既存のC資源の境界からgzipデコーダーに渡す。C側は取得呼び出しが戻るまでに借りた圧縮データの利用を終える。公開添付物を対象に、gzipの単一メンバー、入力全体の消費、CRC・元の長さと展開上限を検査し、成功後にだけ私有の一時領域の長さと位置指定読取りを貸す候補を試す。tarの解釈と差分はSPGで行い、最終報告は入口の成功時に確定する。Python試作は同じ入力と受け入れ条件で比較する。 [バッファの上限](../PROTOCOL.md#読み取り上限を実行入口で指定する)・[C資源の範囲](../PROTOCOL.md#c-の資源を範囲内で使う)

現在の `with_file_input` はパスを開き、C側で書き終えた一時領域をSPGの位置指定入力として借り直す入口を持たない。既存のC資源で範囲読取りを試し、実行費用、必要なアダプター、失敗時の出力保持を調べる。他でも同じ接続が必要になった場合は、成功済みの一時入力を同じ実体のまま型付きで渡す操作を比較する。展開前の入力の承認と、最終の確定・展開上限は両方式で維持する。 [現在の位置指定入力](../PROTOCOL.md#同じファイルから指定範囲を読む)

macOS arm64でCの境界だけを試した。公開二版を展開して位置指定で読み直し、全バイトがPythonの結果と一致した。各版で64 MiBの上限内の実長と、その1バイト手前の上限を照合した。切り詰め、CRC不一致、余分な末尾、連結メンバー、非gzipの入力も拒否した。私有の記述子を標準ストリームから分離し、標準入力を閉じた実行でも同じ結果を得た。Mizumeへの接続時は、読取り成功時だけ借りた出力を解析し、読取り予算と解放結果を発行条件に含める。 [C ABIの再現](https://github.com/rvo-jp/Mizume/tree/a0d95fd646daa1db0b4eac5b4e8ae0060824c838/benchmarks/native/verified_gzip_range)・[二版の照合値](../measurements/binary-layout/sha256-native-emission/public-release-diff.json)

Mizumeの実行ファイルに固定版zlibを含む静的アーカイブをつないだ。承認値と一致した一覧を一度だけ保持し、選んだダイジェストでgzipの所有バッファを照合してから、その同じバイト範囲を展開に渡した。tarの走査を既存コンポーネントから派生し、公開二版の一覧が独立したPythonの結果と一致した。発行前の19条件と、位置読取り予算の超過・解放失敗で以前の出力を保つことを確認した。外部C呼び出しを含む版に `publish_output_on_success` を指定すると現行のKernelは `output_commit_unknown_effect` で拒否する。試作は解放後の成功分岐で一度だけ保存する。 [固定した実装](https://github.com/rvo-jp/Mizume/tree/c786dc53a3284008952caaac51f840a2af59ac25/benchmarks/files/verified_release_cli)・[発行と負例の記録](../measurements/binary-layout/sha256-native-emission/native-release-scan.json)

同じ関数で二版を順に走査し、出力先を呼出し側の所有バッファの二区画にした。公開二版から317,321バイトと322,163バイトの一覧を収めた。二版目の一覧の承認違いと別の添付物では旧報告を保持した。macOS arm64とRosetta x86_64で、両構成の固定アーカイブを指定した同一のSPGを発行し、同じ一覧長と失敗時保持を確認した。 [二版の格納の再現](https://github.com/rvo-jp/Mizume/tree/1f93d3eed518fcf36c5f620c7498630c6d163557/benchmarks/files/verified_release_cli)

### ネイティブCLIで照合から差分保存まで行う

試作に各版の索引と差分計算をつないだ。統合版の `release-diff` では、tarのヘッダー、Git PAX、終端と次の位置の計算を標準モジュール `source_tar` にまとめた。非圧縮の `tar-manifest` とgzip二版の比較が同じモジュールを取り込む。既存の借用バイトと所有レコードで表せるため、コンパイラの型や資源モデルの変更は不要だった。アプリは一つの共有SPGを指定し、それぞれの読取り予算を使う。Cアーカイブは固定gzip展開と位置指定の私有資源に使う。発行後のCLIを構築ディレクトリの外に移し、実行ファイルの探索パスを空にして採点した。 [製品の発行と制約](../../apps/release-diff/README.md)・[共有モジュール](../../stdlib/README.md#source_tar)

macOS arm64、Rosetta x86_64、Debian arm64で、38アプリの552条件、うち `release-diff` の5条件を発行時に照合し、3環境のSPGが一致した。独立の13条件では、公開二版の追加28件・内容変更33件、順不同の削除・モード変更、最大8,192メンバー・名前256バイト、上限超過、二版目の不成立時の旧報告保持を確認した。非圧縮版は公開二版を含む25条件で旧版と同じ標準出力・標準エラー・報告・終了値だった。 [発行物のハッシュと独立採点](../measurements/binary-layout/sha256-native-emission/release-diff-cli.json)

GNU/Linux x86_64のソース発行にも対応した。Debian 13.8のamd64ユーザーランドをQEMUで動かし、固定zlibとアダプターを別の作業領域で二度ビルドして同じアーカイブSHA-256を得た。コンポーネントには対応ターゲットの承認値一件を加えた。保存条件5件、最大件数と公開二版を含む独立13件を照合した。別内容の正常な静的アーカイブはダイジェスト不一致で拒否された。x86-64 ELFは動的なzlibを要求しない。macOS arm64の再発行物は公開v0.5.0の実行ファイルとバイト単位で一致した。 [発行・照合記録](../measurements/binary-layout/sha256-native-emission/release-diff-linux-x86_64.json)

Apple M1上で、同じ入出力を使い `tar`、`flate2`、`sha2` を組み合わせたRustのネイティブ対照と比較した。条件を切り替えながら各21回を採取したCPU時間の中央値は、公開二版でMizume 234.8 ms・Rust 220.5 ms、各8,192件の索引の比較でMizume 43.5 ms・Rust 69.4 ms。Mizumeの最大常駐メモリの中央値は双方で約4 MB多かった。この計測にはgzipの実装差と一時領域のI/Oが含まれる。共有化前の実行ファイルとCPU時間は同程度だった。 [実行時間の対照と再現手順](https://github.com/rvo-jp/Mizume/tree/915a7fa191b88bfe1fc7dc57c6af441337cb3f62/benchmarks/files/verified_release_cli)・[計測結果](../measurements/binary-layout/sha256-native-emission/release-diff-cli.json)

### Cから借りた入力と出力でSHA-256を使う

同じ標準モジュールを、Cから読み取り専用の入力と書込み可能な出力を借りる部品につないだ。全入力を吸収して確定後に32バイト書く。生成したヘッダーをC++で取り込み、静的アーカイブと単体オブジェクトで、非整列と前後の重複を含む39条件を照合した。共有ライブラリでも32バイトと後続の保存値を確認した。保持条件13件を使い、型が正しくてもダイジェストを変える候補は確定と発行を拒否した。

macOS arm64ではファイルCLIと同じ命令生成を、v0.4.0公開後の開発版 `2a6bfe7d` に統合した。37本のCLIは公開版と同じSPG・実行ファイルで547条件を通った。公開ソースのgzipで、同じC++クライアントにリンクした処理時間の中央値はSPGの計算18.57 ms、命令版3.31 ms、Rustの `sha2` 2.67 ms。ファイルを読んだ後の呼出しだけを計った。GNU/Linux arm64のライブラリではSPGを生成し、Debianの同じ試行は19.72 msとRust 2.49 msだった。 [固定した再現](https://github.com/rvo-jp/Mizume/tree/3d2fb42e2dae06e11577e7872c1cf07d25b528ce/benchmarks/native/sha256_buffer)・[保存条件と各試行](../measurements/binary-layout/sha256-native-emission/c-abi.json)

Debian arm64で、成果物の中にCPU機能の判定を保持する方式も試した。完全な64バイトを初めて処理するときだけ照会し、並行する最初の呼び出しは同じ結果を記録できる。公開ソースのgzipで、SPGの計算19.94 ms、試作3.35 ms、Rust 2.45 ms。共有ライブラリ、静的アーカイブ、単体オブジェクトで同じABIと結果を確認した。静的アーカイブと単体オブジェクトでは8並行の初回呼び出しを試し、後続64回に機能照会は追加されなかった。単体オブジェクトの観測用コピーで、機能ビットをマスクするとSHA命令経路への到達は72回から0回になった。この試作は、ライブラリを組み込む環境での `getauxval` のシンボル解決を考慮するため研究枝に置いた。 [固定した再現](https://github.com/rvo-jp/Mizume/tree/ed7174c3689fcd4e43f20a165a1bae32a741afd4/benchmarks/native/sha256_linux_library)・[各試行と経路](../measurements/binary-layout/sha256-native-emission/linux-library-trial.json)

GNU/Linux arm64の共有ライブラリに限り、ELFローダーから `AT_HWCAP` を受けて内部関数を選ぶIFUNCも試した。`getauxval` の参照を追加せず、外部依存とC公開名を維持できた。GNU ldの成果物はローカルIFUNCと `IRELATIVE` 再配置を一つ持つ。同じリンク済みC++実行ファイルで各共有ライブラリを差し替えて39条件を照合し、glibc 2.41と2.36の `dlopen` でも一致した。観測用に機能ビットを落とすと命令経路が4回から0回になった。静的アーカイブと単体オブジェクトは従来版と同じバイトだった。 [Arm ABI](https://github.com/ARM-software/abi-aa/blob/main/sysvabi64/sysvabi64.rst#gnu-c-library-ifunc-interface)・[固定した再現](https://github.com/rvo-jp/Mizume/tree/6ee2a6106be7c1965874657c29abc7ea8a74f39b/benchmarks/native/sha256_ifunc)

同じC++実行ファイルで公開ソースのgzipを7回ずつ処理したCPU時間中央値は、SPG 19.28 ms、遅延照会3.25 ms、IFUNC 3.15 ms、Rust `sha2` 2.39 ms。IFUNCの主な利点は照会シンボルと初期化状態を持たずに済む点。試作は研究枝に置き、採用は実際の共有ライブラリ利用側と、対応するローダー・CPUの条件を確認して判断する。 [各試行と生成物](../measurements/binary-layout/sha256-native-emission/linux-ifunc-trial.json)

研究版では、借用範囲を64バイトずつ吸収する49ノードを標準モジュールへ加え、Cとtarの利用側からそれぞれ42ノードを削減した。既存のCLI二本と静的ライブラリに `update_module` を適用すると、既存IDと39条件を維持し、生成された実行ファイルと静的アーカイブのSHA-256が一致した。新関数を使うCのヘッダーとアーカイブ、三つのtarの出力も一致した。任意の分割で順に渡す用途では、呼出し間の端数の保持を別に設計する。 [固定した再現](https://github.com/rvo-jp/Mizume/tree/1616d612bb03e1dcb028ffa3d9939851a979ba96/benchmarks/native/sha256_span)・[移行記録](../measurements/binary-layout/sha256-native-emission/span-reuse.json)

## 再現

[入力の直接取得先とSHA-256](../measurements/binary-layout/layouts.json) を使い、各コマンドの引数にファイルとそのハッシュを渡す。記録の `compiler_commit` を作業ツリーに取得し、`cargo build --locked --release` で対応する処理系を用意する。実行モジュールは `runner_commit` の作業ツリーから起動する。

- 固定領域は `python3 -m benchmarks.files.binary_pack_wave <mizume> --input <WAVE> <SHA256>` に音声を4件渡す。ZIPは `python3 -m benchmarks.files.binary_pack_zip <mizume> <CSV> <SHA256>` で照合する。
- EOF後のZIPは `python3 -m benchmarks.files.binary_pack_zip_stream <mizume> <CSV> <SHA256>` を実行し、データ記述子型には `--data-descriptor` を加える。バイト単位の対照は `git show 6daf1f30:benchmarks/files/binary_pack_zip_stream.py` から取り出し、同じ出力先の宣言を `for mode, source, data` のループ内へ移して `folder / f"archive-{mode}.zip"` に置き換える。`PYTHONPATH` を新しい実験の作業ツリーに設定し、同じ引数でそのファイルを実行する。
- Linuxのシーク比較は、同じモジュールの `streaming_component(False)` と `streaming_component(True)` を `binary_pack_zip.build` で発行する。実行ファイルにパイプで表を渡し、`strace -qq -yy -e trace=lseek` で作業出力のシークを数える。失敗対照には `-e inject=lseek:error=EIO` を加える。
- 共通のWAVE宣言は、Rust対照を `cargo build --locked --release --manifest-path benchmarks/files/wave_layout_rust/Cargo.toml` でビルドする。`python3 -m benchmarks.files.wave_shared_layout <mizume> --rust <wave-layout-rust> --input <WAVE> <SHA256>` に同じ音声4件を渡す。
- 未知長WAVEの比較では、`ef68571d` の `benchmarks/files/projection_rust/Cargo.toml` から `--bin wav-wrap-rust` をリリースビルドする。`1bdf7ea8` の [アプリ手順](https://github.com/rvo-jp/Mizume/tree/1bdf7ea8/apps/wav-wrap-stream) でMizume版を発行する。`python3 -m benchmarks.files.wav_unknown_length <wav-wrap-rust> --mizume <wav-wrap-stream> --input <WAVE> <SHA256> <反復数> --rounds <計測回数>` に走行音1回、飛行音1回、走行音10回を渡す。
- 6チャンネルの試作は `ce1318c8` から `python3 -m benchmarks.files.wave_multichannel <mizume> <wav5196.wav>` で再現する。ドライバーは測定中だけ作ったGit履歴へ旧版を承認として置く。
- 採用版の発行と拒否を再現するには [固定した再生コード](https://github.com/rvo-jp/Mizume/blob/fcf6f0e57b772fb1689c2f3ff050d9923d4195f9/benchmarks/files/wave_release_migration.py) のチェックアウトで `python3 -m benchmarks.files.wave_release_migration <v0.2.0の処理系> <候補の処理系>` を実行する。Gitタグ `v0.2.0` を取得しておく。承認用のGit保存版は試行ごとに作成し、旧SPGと採用後のSPGを記録のSHA-256と比較する。
- `auto` の改訂は、同じ再生コードの [終端処理を含む版](https://github.com/rvo-jp/Mizume/blob/80a2cb6e38af80a28347f6bc6e69ed0efaf3d510/benchmarks/files/wave_release_migration.py) で前のコマンドに `--auto-baseline <長さ指定の処理系>` を追加する。`--auto-baseline` は観測記録の `prior_toolchain_commit` の処理系。対応する以前の製品版をGit履歴から取得する。
- Rustの対照は `84c6550b` で `cargo build --locked --release --manifest-path benchmarks/files/wave_layout_rust/Cargo.toml` を実行し、`python3 -m benchmarks.files.wave_layout_control <wave-layout-rust>` で確認する。対照の負例は別のディレクトリでRearとSideの定義値を交換してビルドし、`--swapped <別の実行ファイル>` で渡す。
