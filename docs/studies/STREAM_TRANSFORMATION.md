# 状態を持つファイル変換の合成を検査する

テキスト処理のパイプラインで、改行の正規化を後段の処理も吸収するなら、中間ファイルを作る段を省ける。利用側の仕様が変わって省略できなくなったとき、Kernel が全入力を照合して反例を返せれば、エージェントによる実装の読み合わせと試験例の探索を減らせる可能性がある。

## 照合する範囲

バイトと EOF を受け取り、次状態と最大2バイトの出力を返す決定的な遷移を構造操作で作った。Mizume で共有ライブラリにし、到達可能な状態ごとに全256バイトと EOF を実行して遷移表を得た。比較は二つの変換の状態と、まだ相殺できない出力を組にして進む。片方の出力が遅れる場合は一致する接頭辞を除いて比較を続け、各遷移の前後で EOF を検査する。この方式は有限状態変換の比較に基づく。[Mohri の論文](https://aclanthology.org/J97-2003/)

| 変更 | 観測 |
| --- | --- |
| 区切りをすぐ出力する版から、次の文字か EOF で出力する版へ変える | 到達可能な2組、512遷移の照合で、すべての有限バイト列の出力が一致 |
| CRLF の正規化を CR の全削除に置き換える | 単独の CR が最短の反例 |
| アンダースコアを単語文字に加える | アンダースコアを含まない全入力で互換。同時に入り込んだ誤変更は、短い781例に含まれなかった開き角括弧1バイトを反例として検出 |
| CRLF の正規化を単語区切りの圧縮の前から省く | 4組、1024遷移の照合で、すべての有限バイト列の出力が一致。単語文字にアンダースコアを追加しても成立 |
| 利用側が CR を本文として残すように改訂する | 正規化の省略で CRLF の出力が変わることを検出 |

## 実行ファイルと対照

同じ遷移表から、所定の入力上限に対する出力の最大量を求めた。64 MiB までの入力で、総出力量の上限は64 MiB。1回の読み取りが32768バイトの場合、遅延出力を含む変換には、任意の到達可能な開始状態から最大32769バイトのバッファが必要だった。

研究用の生成器はこの上限をネイティブ実行ファイルに反映した。独立した36例、32 MiB の入力による4成果物、上限超過・EOF・同一入出力・書き出し失敗を含む6例が通った。CRLF 変換の9例を Git の改行処理と、区切り処理の9例を GNU coreutils 9.12 の `tr` と照合した。 [実測値](../measurements/stream-transformation/results.json)・[Git の改行属性](https://git-scm.com/docs/gitattributes)・[GNU coreutils マニュアル](https://www.gnu.org/software/coreutils/manual/coreutils.html)

Rust と C++ に同じ遷移の公開境界を実装すると、両方とも照合した3598遷移が Mizume と一致した。この試作で確認できたのは有限の状態・作用・出力を宣言した場合の全入力照合と出力上限の導出。照合は研究用の外部スクリプトが行う。正本の利用条件に結び付けた証明の維持、契約を用意する費用、実エージェントの往復、並行した入出力、クラッシュ時の永続性と実行性能は未評価。

## 再現

ローカル研究ブランチ `research/stream-transduction` の `39f1e3a` に再現コードがある。macOS arm64 で実測した。

```sh
cargo build --release --locked
python3 -m benchmarks.files.stream_transducer --gnu-tr /path/to/gnu/tr
```

## CSV の区切り形式を変えても値を保持する

行外の区切り文字がカンマのファイルを、セミコロン区切りに移す。引用符内のカンマ、セミコロン、重ねた引用符、CRLF はデータとして保持する。この試作の入力契約は ASCII の印字可能文字、引用符、CRLF と LF。引用されていない空行は対象から外し、ヘッダーや列数は解釈しない。ファイル全体の出力は各フィールドを引用し、行末に LF を使う。 [RFC 4180 の文法](https://datatracker.ietf.org/doc/html/rfc4180#section-2)

旧形式と新形式をフィールド値・列境界・行境界のイベントに変換する遷移と、新形式への直列化を、構造操作でネイティブ化した。受理できる元の入力では、新形式として読めることと、読んだイベントが完全に一致することを別々に証明した。どちらも到達可能な12状態組、594遷移を照合した。元の文法で EOF に到達できる最短の続きを使うことで、空欄や引用符の途中を誤って反例にしない。改行を一律に変換する案は引用符で囲んだ CRLF の4バイト、利用側の区切り形式を変更しない案はカンマ1バイトが最短の反例だった。

導出した実行ファイルは到達可能な10状態を使い、64 MiB の入力に対する192 MiB + 3バイトの出力上限を計算した。正常171例には引用符や CRLF が読込み境界にまたがる例も含む。文法違反の7例では既存の出力ファイルを変更しなかった。Rust の `csv` 1.4.0 と C++ の `csv-parser` 5.8.0 は、正常171例すべてで入力・出力を同じ値として読み取り、両方のライブラリで移行しても同じバイト列を生成した。小さな変換と入力言語を512組生成し、長さ8までの全入力を列挙する対照でも最短反例の判定が一致した。 [Rust の公開 API](https://docs.rs/csv/1.4.0/csv/)・[C++ の配布版](https://github.com/vincentlaucsb/csv-parser/releases/tag/v5.8.0)

| Rust の `csv` が同梱するデータを繰り返した入力 | バイト数 | 融合して生成 | Rust ライブラリ | C++ ライブラリ |
| --- | ---: | ---: | ---: | ---: |
| GTFS の停留所時刻 | 33,281,184 | 128.9 ms | 152.2 ms | 331.5 ms |
| ゲームの記録 | 31,200,000 | 110.5 ms | 270.7 ms | 628.9 ms |

macOS arm64 で各7回、ファイルの読取りから出力先の置換までの中央値。各回で三方式の出力ハッシュが一致した。Rust は32 KiB のバッファを指定した。C++ はファイル向けの入力とバッファ付き出力を使った。生成器はフィールドの配列を作らず、合成した遷移を1パスで実行する。同じ遷移表の生成は従来方式でも可能。比較できたのは、指定した入力に対する、今回の融合した実行方式と二つの既存ライブラリの差。一般的な CSV の機能、各対照の不正入力時の方針、エージェントが文法と契約を用意する費用は測定範囲外。 [入力の識別子と全試行](../measurements/csv-contract-migration/results.json)

ローカル研究ブランチ `research/csv-contract-migration` の `ce3c75b` で再現する。対照に使う固定版は [C++ の csv.hpp](https://github.com/vincentlaucsb/csv-parser/releases/download/v5.8.0/csv.hpp)、[Rust の csv](https://static.crates.io/crates/csv/csv-1.4.0.crate)、[csv-core](https://static.crates.io/crates/csv-core/csv-core-0.1.13.crate)。

```sh
cargo build --release --locked
python3 -m unittest benchmarks.files.test_regular_domain
python3 -m benchmarks.files.csv_migration --pinned-controls /path/to/downloads --repetitions 7
```

## 選択した行の出力と件数を結び付ける

行を選ぶ二つのアプリは、更新式で件数と直前の選択を持つレコードを組み立て、後から件数を取り出して出力していた。ランタイムが既に判定した選否から件数を求め、宛先を置換した場合だけ両方を返す意味を追加した。アプリ側は一行を選ぶかどうかを示す値と、その件数を表示する項目を指定する。途中まで実際に書いた後で容量超過した試験では、宛先と呼び出し側の二つの件数が元のまま残った。 [件数を受け取る仕様](../PROTOCOL.md#読み取りと同時に行を選ぶ)・[失敗時の試験](../../benchmarks/files/test_line_select.py)

確定済みアプリの構造を編集して発行し直した。入口と保存条件のIDを保ち、`jsonl-salvage` は88→50ノードで9条件、`line-select` は122→80ノードで10条件を通った。どちらも共通の入出力診断を使う。ノード数はコンポーネント本体の値で、エージェントのトークン数や構築時間は別途測る。 [jsonl-salvage](../../apps/jsonl-salvage/salvage.component.json)・[line-select](../../apps/line-select/select.component.json)

macOS arm64の同じ処理系で旧構造と新構造をコンパイルした。約64 MiBの入力に `error ` で始まる行を選ぶ処理を適用し、実行順を交替した7試行で終了値、標準出力、標準エラー、宛先のSHA-256を照合した。短い行には `error ` と92個の `a`、続いて `info ` と93個の `b` を各一行入れ、全行を選ぶ条件では二行目も `error ` と92個の `b` にした。長い行は先頭の形式を変えず、本文を各90,000、70,000バイトにした。各二行を全体が64 MiBの上限に収まる回数だけ繰り返した。

| 入力 | 旧構造のCPU時間（ms） | 件数を受け取る構造（ms） |
| --- | ---: | ---: |
| 短い行の半分を選ぶ | 39.64 | 38.20 |
| 短い行をすべて選ぶ | 53.12 | 50.94 |
| 窓をまたぐ長い行 | 20.47 | 20.26 |

各値は中央値。今回の入力ではCPU時間とピーク常駐量は同程度だった。 [生の試行と出力の照合値](../measurements/line-selection/derived-counts/results.json)

## 二つの入力を同時に借りる

行の比較と行マスクでは、二つの読み取り窓から現在行を借り、同じ結果から両側を進める。マスク適用は対応する `0`・`1` を検査し、選択した行を元のバイトで書き出す。マスクに過不足や不正な値があれば、途中まで書いた出力を破棄して行番号を返す。この二つの実装は読み取り予算、行の組み立て、出力の置換を共有する。 [行比較](../../apps/line-compare/README.md)・[行マスク](../../apps/line-mask/README.md)

独立したRustの対照も、入力ごとに32 KiBの窓から行を借り、境界をまたぐ行だけ取り置く。マスクの宛先はバッファ付きの一時ファイルで置き換える。行比較13件、マスク14件の保存条件で、両方式の終了値・出力・診断・ファイル状態が一致した。macOS arm64 で、約64 MiBの主入力を各条件で処理した。試行順を入れ替え、最初の一回を除く7回のCPU時間中央値を示す。マスクの結果は全バイトのSHA-256で照合した。 [比較コード](../../benchmarks/files/line_pair_runtime.py)・[行比較の試行](../measurements/line-pair/rust-comparison/compare.json)・[行マスクの試行](../measurements/line-pair/rust-comparison/mask.json)

| 操作と入力 | Mizume CPU ms | Rust CPU ms |
| --- | ---: | ---: |
| 同じ行数の短い行を比較 | 92.29 | 91.53 |
| 約64 KiBの行を比較 | 26.06 | 24.35 |
| 一方が早く終わる短い行を比較 | 71.09 | 74.08 |
| 短い行にマスクを適用 | 229.15 | 191.68 |
| 約64 KiBの行にマスクを適用 | 35.66 | 36.55 |

行比較のCPU時間はRustの約96〜107%。長い行のマスクも同程度。短い行のマスクでは通常ビルドがRustより約20〜28%多くCPU時間を使った。後者は、別の試行でClangを `-O3` にすると128.78→120.64 ms、`-O2 -flto` では114.23 msになった。同じ試行のRustは100.78 ms。両方の設定で全保存条件に合格した。ビルド設定で差の一部が変わるため、短い行の性能差をグラフ表現やバッファ方式だけには帰せない。通常のビルド設定を維持した。 [コンパイラ設定別の試行](../measurements/line-pair/rust-comparison/mask-compiler-flags.json)

```sh
work="$(mktemp -d)"
cargo build --release --locked --manifest-path benchmarks/files/projection_rust/Cargo.toml \
  --target-dir "$work"
python3 -m benchmarks.files.line_pair_runtime compare "$work/compare.json" \
  "$MIZUME_LINE_COMPARE" "$work/release/line-compare-rust"
python3 -m benchmarks.files.line_pair_runtime mask "$work/mask.json" \
  "$MIZUME_LINE_MASK" "$work/release/line-mask-rust"
```

`MIZUME_LINE_COMPARE` と `MIZUME_LINE_MASK` は各コンポーネントから発行した実行ファイル。設定比較では、`file_runtime.c` を使う Clang 呼び出しの末尾に `-O3` または `-flto` を加えて発行し、同じマスク計測に `--variant LABEL EXECUTABLE` で加える。

片側を標準入力にできる改訂では、同じ入力上限と二重指定の拒否をRust対照にも追加した。パイプを含む16件の保存条件を両方式で照合してから、通常ファイルの比較も再実行した。CPU時間の中央値は、短い行で Mizume 118.65 ms、Rust 95.79 ms、長い行で27.69 msと31.92 ms、片側が早く終わる場合は82.49 msと75.29 msだった。 [現行の比較と保存条件](../measurements/line-pair/rust-comparison/compare-with-stdin.json)

## 借りた行と数値を組み合わせる

[行番号付け](../../apps/line-number/README.md) と [JSON Lines の包み直し](../../apps/jsonl-envelope/README.md) は、現在の行、十進の整数、固定バイトを宣言順に書き出す。同じ行出力を使い、入力と出力の上限、LFの保持、失敗時に既存の出力を保つ条件をそれぞれ検査した。後者は標準ライブラリで検査したJSONの値を借りたまま書く。

通常ファイルを使う行番号付けで、同じ32 KiBの読取窓、16 KiBの出力窓、宛先の置換を持つ[Rust対照](../../benchmarks/files/projection_rust/src/bin/line-number-rust.rs)を用意した。Rustでは `memchr` と `itoa` を使った。全出力のSHA-256を照合し、各方式の順番を入れ替えて入力ごとに7回測った。下表は換算したCPU時間の中央値（ms）。

| 入力 | 当時の一般経路 | 全片をまとめる試作 | 二桁ずつの数値変換 | 完全LTO | Rust |
| --- | ---: | ---: | ---: | ---: | ---: |
| 約64 MiBの短い行 | 510.10 | 517.09 | 487.11 | 484.14 | 307.88 |
| 約64 MiBの長い行 | 67.18 | 70.22 | 67.83 | 66.37 | 64.28 |
| 8 MiBの空行 | 528.16 | 557.66 | 534.26 | 535.46 | 255.50 |

短い行の差は、出力片を一度に渡す変更では縮まらなかった。数字の変換とLTOで短い行は約5%改善したが、空行が密集する入力では同じ改善が起きなかった。いずれの試作も一般経路へ採用しなかった。 [入力条件と各試行](../measurements/file-transform/line-number.json)


## 固定した出力を行の規則から組み立てる

改行探索で窓の先頭の1、8、16バイトを先に調べる試作では、空行で5〜6%程度改善したが、短い非空行では改善しなかった。行番号の出力を限定して、各行で独立に整数を変換し、いくつもの出力片を渡す費用を切り分けた。まず借りた行に1始まりの番号を束縛し、`line-number` と `line-slice` からカウンターの更新を除いた。この番号は出力されない行でも進む。

コンパイラは、状態を変えずに全行を残し、行番号と元の行を決まった順に書く構造を検出する。その場合、十進の桁列を一行分ずつ進め、固定バイトと元の行の長さを合わせて一回の容量検査を行う。通常の選別、計算した数値、部分ビュー、独自の文法境界は一般の出力経路で処理する。複数の固定片を両経路で照合し、空行、複数桁、境界をまたぐ行、出力上限で保存条件が一致した。 [照合](../../benchmarks/files/test_line_number.py)

| 入力 | 一般経路 CPU ms | 専用経路 CPU ms | Rust CPU ms |
| --- | ---: | ---: | ---: |
| 約64 MiBの短い行 | 211.95 | 148.22 | 124.34 |
| 約64 MiBの長い行 | 38.53 | 36.14 | 33.90 |
| 8 MiBの空行 | 338.13 | 183.90 | 154.63 |

Mac arm64で順序を入れ替えた7回の中央値。三方式の出力SHA-256と、Mizume二方式の9件の発行条件を照合した。短い行で約30%、空行で約46%短縮した。どちらも同時測定のRustより約19%多くCPU時間を使った。 [入力と各試行](../measurements/file-transform/ordinal-output/results.json)

再現用の短い行は `alpha 12345 omega\n`、長い行は `ab01` を15,000回とLF、空行はLFのみ。指定の入力容量を超えない最大の繰り返し回数を使う。一般経路は同じ番号の束縛と出力片を保ち、行選択を真の定数に限る最適化の判定を外して発行できる。例えば [両経路の照合試験](../../benchmarks/files/test_line_number.py) と同じ方法で、実行時に真となる論理和に置き換える。


## 同じ規則で両端を比較する

`line-uniq --key trimmed` は現在行と直前の行を同時に借り、前後の空白とタブを除いたキーで比較する。出力には区間の最初の行をそのまま使う。Rustの対照も読み取り窓と出力上限をそろえた。対照は同じ行が続く間は既存バッファを使い、キーが変わるたびに次の比較用にキーをコピーする。Mizumeは行の借用期間をランタイムで管理する。両方式で14件の保存条件と、各試行の出力SHA-256を照合した。 [アプリと発行](../../apps/line-uniq/README.md)・[Rust対照](../../benchmarks/files/projection_rust/src/bin/line-uniq-rust.rs)

標準の空白除去を `view_trim_where` へ変え、判定を一つの述語に保ったまま前後の探索を生成した。公開関数の署名・ID・借用元を保ち、標準ライブラリから36ノードを削除した。両端を一バイトずつ調べる試作は、長い前置空白のある行の処理で旧版の31.23 msに対し98.38 msかかった。先頭の長い区間に既存のベクトル探索を再利用する版を採用した。

| 約64 MiBの入力 | Mizume前版 CPU ms | Mizume改訂 CPU ms | Rust CPU ms |
| --- | ---: | ---: | ---: |
| 短い行、完全一致 | 172.41 | 168.78 | 93.96 |
| 短い行、前後の空白を除いて比較 | 452.77 | 372.38 | 161.64 |
| 約60 KiBの長い行、前後の空白を除いて比較 | 36.69 | 37.89 | 34.43 |
| 約36 KiBの前置空白を持つ行 | 45.81 | 43.59 | 82.96 |

Mac arm64で、同じ三つの実行ファイルの順番を入れ替えた7回の中央値。短い行の空白除去は前版より約18%短くなり、Rustの約2.3倍。入力の長さと空白分布で結果は変わる。 [入力と試行](../measurements/file-transform/trimmed-keys/results.json)

```sh
work="$(mktemp -d)"
cargo build --release --locked --manifest-path benchmarks/files/projection_rust/Cargo.toml \
  --target-dir "$work"
python3 -m benchmarks.files.line_uniq_runtime "$work/trimmed-keys.json" \
  "$MIZUME_LINE_UNIQ" "$work/release/line-uniq-rust" --variant previous "$PREVIOUS_LINE_UNIQ"
```

`MIZUME_LINE_UNIQ` は [アプリの発行手順](../../apps/line-uniq/README.md#ビルド)で得た実行ファイル。比較前版はコミット `eee9bbe1` で同じ手順を使う。


同じ標準の更新を、すでに発行済みの二つのCLIに `update_module` 一回ずつで適用した。両方で旧版の入口と要求IDを保ち、各36ノードを削除し、`line-trim` の10件と `line-uniq` の14件を再検証した。空白の規則を意図的に変えた候補は、両方の発行で保持条件により拒否され、確定済みSPGと実行ファイルを保存した。 [発行時の再現](../../benchmarks/files/shared_trim_update.py)・[照合結果](../measurements/file-transform/trimmed-keys/module-update.json)

### 直前行のキーを保持する試作

`line-uniq` の現行版は、空白を除く比較で現在行と直前行をそれぞれ正規化する。正規化した現在行のオフセットと長さを次の比較に渡す形を、出力された LLVM IR で試作した。入力行は既存規則の範囲で借り、出力には元の行を使い続ける。別の試作では Clang のリンク時最適化で、生成した IR と C ランタイムをまとめた。各方式の14件の保存条件と出力ハッシュを照合した。

| 約64 MiBの入力 | 現行 | リンク時最適化 | キーを保持 | 両方 | Rust |
| --- | ---: | ---: | ---: | ---: | ---: |
| 短い行、完全一致 | 107.88 | 91.98 | 109.09 | 91.78 | 67.53 |
| 短い行、前後の空白を除いて比較 | 241.77 | 204.91 | 201.92 | 160.28 | 113.71 |
| 約60 KiBの行 | 23.16 | 23.03 | 22.89 | 23.91 | 23.53 |
| 約36 KiBの前置空白を持つ行 | 30.34 | 30.97 | 28.18 | 27.58 | 53.22 |

macOS arm64で各7回、実行順を交替したCPU時間の中央値をミリ秒で示す。両方を使う方式は短い空白付きの行で約34%短く、同じ入力のRustの約1.41倍。別の負荷のある試行でも、同じ入力で407→260 ms、Rustは190 msだった。リンク時最適化は他のターゲットでの生成や発行費用の比較が残る。キー保持はこのアプリのIRを直接変えた試作で、言語に追加する価値を判断するには、別の処理で繰り返し高価なキーを導く実例が必要。 [CPU時間と出力の照合](../measurements/file-transform/trimmed-keys/adjacent-key-trials.json)

## 標準入出力で処理をつなぐ

既存の正常行の選別、項目伏字、集計を、発行後の実行ファイルで `jsonl-salvage - - | jsonl-redact - - secret | jsonl-sum - value` とつないだ。次の入力をパイプに渡すと、最初の値40と最後の値2を合計し、文法に反する行を除いた三行を数えた。 [正常行の選別](../../apps/jsonl-salvage/README.md)・[伏字](../../apps/jsonl-redact/README.md)・[集計](../../apps/jsonl-sum/README.md)

```sh
printf '%s\n' '{"secret":"hidden","value":40}' 'malformed' '{"other":1}' '{"secret":[1],"value":2}' \
  | jsonl-salvage - - | jsonl-redact - - secret | jsonl-sum - value
```

標準出力は `{"sum":42,"numbers":2,"rows":3}`。最初の行を `{"value":40}`、二行目を `{"secret":"repeated","secret":2,"value":2}` とした試験では、伏字が終了値65と行2の `duplicate` を返し、データは送らなかった。下流の集計は空入力を正常と判定して `{"sum":0,"numbers":0,"rows":0}` を表示した。Bash の `pipefail` でパイプライン全体の終了値を65にできた。対照では標準出力をいったん変数に格納し、パイプライン全体が成功したときだけ表示して失敗時の表示を防いだ。`result=$(…そのパイプライン…) && printf '%s\n' "$result"` と `pipefail` を同じシェルで使う。

各CLIの保持条件は、そのCLIが読み終えた時点での出力と診断を検査する。パイプライン全体で結果を確定するには、すべての処理の成否と最終出力の対応も必要になる。合成した走査で同じ条件を表す方式には、一時保持の回数、作用の範囲、失敗時に診断に使える状態を比較する余地がある。
