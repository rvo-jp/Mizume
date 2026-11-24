# Unicode 規則のリリース間変更

既存の公開 API 試験では移行と復旧のどちらか一方を無償にしても目標に届かなかった。次の候補は、処理系が外部仕様の版・実装との対応を保持し、仕様改訂時に挙動の変化と回帰を区別できる構築方式。実際に公開された変更を使い、既存の生成器と適合試験に任せられる仕事を除く。

## 対象と反証条件

開発用の対象は utf8proc。以前 ABI 調査に使った v2.7.0 を起点とし、v2.10.0 までの正式なリリースタグをすべて含める。Unicode の版を更新するだけの変更と、生成器や手書きの規則を変更する必要があったものを区別する。最初に調べる API は、過去の文脈が次の判定に影響する `utf8proc_grapheme_break_stateful`。旧クライアントを固定し、各版が公称する Unicode バージョンの公式 GraphemeBreakTest を、対応するネイティブ実装と前後の版に同じ入力で実行する。各文字間の境界と入力列全体の合否を区別し、版をまたいで同一列の期待値が変わった場合と、試験の追加・削除を分ける。

外部仕様・旧版・CI は Rust・C++ にも同様に渡す。既存ライブラリの版更新で終わる下流の利用と、ライブラリ自体が新規則を実装する保守を分ける。適合データの再生だけで実装方法・全入力での互換性・エージェントの費用は決定できない。規則の意味を人手で再記述する費用も含め、導入と二つ以上の実在変更で両対照の 30% 以下を説明できた場合だけ反復比較に進む。独立した評価用プロジェクトは別に確保する。

## 公式適合列で観測できた変更

区間には 2.7.0、2.8.0、2.9.0、2.10.0 の 4 タグがあった。macOS arm64 で各タグのライブラリを独立にビルドし、2.7.0 の公開ヘッダーとライブラリで一度だけコンパイル・リンクした C17 利用側を使い回した。実際にロードしたライブラリ名の版と Unicode 版の双方を実行時に照合した。各列の先頭で状態を 0 にし、隣接する全コードポイント間を順に問い合わせた。先頭と末尾の境界は API の判定数に含まない。4 コーパスの異なる入力列は合計 1,275 種。 [全 16 組・入力例・境界数](measurements/utf8proc-grapheme-releases.json)

| 利用したライブラリ | Unicode 14.0 | 15.0 | 15.1 | 16.0 |
| --- | ---: | ---: | ---: | ---: |
| 2.7.0 | 0/602 | 0/602 | 7/1,187 | 7/1,093 |
| 2.8.0 | 0/602 | 0/602 | 7/1,187 | 7/1,093 |
| 2.9.0 | 0/602 | 0/602 | 0/1,187 | 0/1,093 |
| 2.10.0 | 0/602 | 0/602 | 0/1,187 | 0/1,093 |

表は不一致行数／公式試験行数。15.0 → 15.1 で追加された入力列は 584 種、共通 601 種で期待値変更は 0。旧版では 7 行の計 8 境界に差が出た。最初の例は U+0915 U+094D U+0924 の末尾の境界だった。実際の更新では、生成器が取り込む属性と、過去の子音・リンカーを覚える処理、公開関数と文字列処理の両方からの呼び出し、追加テストが変更された。期待値だけからその規則を一意に合成することはできない。 [上流の Unicode 15.1 対応](https://github.com/JuliaStrings/utf8proc/commit/46a442b)・[リリース履歴](https://github.com/JuliaStrings/utf8proc/blob/v2.10.0/NEWS.md)

再現は macOS、Clang、Python 3.10 以降で以下を実行する。上流ソースはタグの固定コミットから直接取り出し、各試験ファイルは SHA-256 を検査する。

```sh
git clone --bare https://github.com/JuliaStrings/utf8proc.git utf8proc.git
mkdir -p ucd
for version in 14.0.0 15.0.0 15.1.0 16.0.0; do
  curl -fsSL "https://www.unicode.org/Public/$version/ucd/auxiliary/GraphemeBreakTest.txt" -o "ucd/GraphemeBreakTest-$version.txt"
done
python3 benchmarks/unicode/releases.py utf8proc.git ucd
```

公式試験で旧版と次版の両方が通った二つの移行については、更新を省略してよいかまだ判定できない。次に固定したネイティブ実装の判定に使う属性で入力を分類し、版をまたぐ出力差と反例を探索する。Rust・C++ でも同一の差分検査器を使える。

## 到達可能な境界状態の比較

`python3 benchmarks/unicode/state_diff.py utf8proc.git` は、旧版と新版の実装の出力が分かれる最短のスカラー列を探索する。固定した 4 ソースで公開境界関数が文字から参照する属性は boundclass と、2.9.0 以降の indic_conjunct_break。旧版・新版の両方でこれらの値が一致するスカラーを同じ入力記号にできる。各版の公開ヘッダーでプロパティ取得をコンパイルし、全 1,112,064 スカラーの組を分類する。各記号を先頭に置いた状態 0 から、直前記号と両版の状態値の組を幅優先で探索する。次の記号での境界と更新状態は、両方の実ライブラリから取得する。到達した組を再訪した後の全ての継続は既に同じ問題に含まれる。先頭から連続して状態を渡す呼び方が対象で、外部が任意の整数を状態として渡す場合や途中で版を切り替える場合は含めない。 [実測と全反例](measurements/utf8proc-grapheme-states.json)

| リリース間 | 入力記号 | 到達状態 | 判定した遷移 | 境界が増えた遷移 | 境界が減った遷移 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 2.7.0 → 2.8.0 | 20 | 46 | 920 | 8 | 97 |
| 2.8.0 → 2.9.0 | 18 | 46 | 828 | 0 | 3 |
| 2.9.0 → 2.10.0 | 26 | 87 | 2,262 | 1 | 205 |

中央の移行の最短例は U+0915 U+094D U+0915。最初と最後の移行では旧版が次版の公式適合列に全件合格したのに、例えば U+0020 U+0CF3、U+0020 U+0897 でそれぞれ境界が消えた。全 5 本の最短例の境界列を、取得アダプターを使わない旧 C 利用側で独立に再生した。遷移数は実際の文書内の発生頻度を表さない。これで区別できるのは挙動が変わる場所で、変更が仕様に沿っているかは版を固定した独立の仕様側から照合する必要がある。

最初の比較で「前後の公式 CI に通ったので移行は完了」という判断を 2 例で反証した。変更を自動承認するには、追加の事例を個別に当てる作業をエージェントに依頼する費用と、独立の規則を機械が使える形で調達・更新する費用を区別する。次は既存の規則コンパイラと既存言語のライブラリがこの差をどこまで埋められるかを測る。

## 規則本文から独立して判定する

`benchmarks/unicode/specification.py` は固定した UAX #29 の HTML から GB1〜GB999 の行・順序・判断を取り込み、UCD の書記素属性・絵文字属性・15.1 以降の InCB を使って各境界で最初に適用された規則を返す。Unicode 14.0、15.0、15.1、16.0 の改訂番号は順に 39、41、43、45。同じ読み取り器で 15・15・16・16 規則を取得し、各版の公式適合列の不一致は 0。これは研究用の文字列接頭部照合で、エージェントによる規則の手入力を要しない。未対応の新しい記法・属性・版には読み取り器の再検証が必要になる。 [Unicode 15.0 の既定規則](https://www.unicode.org/reports/tr29/tr29-41.html#Grapheme_Cluster_Boundary_Rules)・[15.1 の既定規則](https://www.unicode.org/reports/tr29/tr29-43.html#Grapheme_Cluster_Boundary_Rules)・[規則名つきの実測](measurements/unicode-rule-oracle.json)

同じ列を、実際の Rust クレートの拡張書記素イテレーターと C++ ICU4C のルートロケールの文字境界イテレーターに渡した。クライアント側では返された UTF-8 バイト位置と UTF-16 コード単位位置をそれぞれスカラー間の境界に合わせた。ICU は配布ソースから common を静的リンクし、同じ配布物のデータファイルを使った。両方式とも実行時に公称 Unicode 版を照合した。

| Unicode | Rust の版 | 公式列で不一致 | 5 反例で規則本文と不一致 | ICU の版 | 公式列で不一致 | 5 反例で規則本文と不一致 |
| --- | --- | ---: | ---: | --- | ---: | ---: |
| 14.0 | 1.9.0 | 0/602 | 0 | 70.1 | 0/602 | 1 |
| 15.0 | 1.10.1 | 0/602 | 0 | 72.1 | 0/602 | 1 |
| 15.1 | 1.11.0 | 7/1,187 | 1 | 74.2 | 0/1,187 | 0 |
| 16.0 | 1.12.0 | 0/1,093 | 0 | 76.1 | 0/1,093 | 0 |

U+0915 U+094D U+0915 の最後の境界は 15.0 では GB999 による分割、15.1 では GB9c による結合だった。旧 ICU のルート規則はこの条件で早くから結合を行い、Rust の 1.11.0 は分割を続けた。言語やライブラリの一般的な正しさはこの比較から判定できない。製品が UAX の既定規則を契約にしたとき、どの版・入力・利用方法で相違が生じるかを示す。Rust 側には実際に生成器・状態遷移・試験を改訂した後続変更がある。下流では Rust・C++ の双方が固定した utf8proc をそのまま利用する選択肢もある。 [Rust 全入力の集計・不一致列](measurements/unicode-rust-controls.json)・[C++ 全入力の集計・反例](measurements/unicode-icu-controls.json)・[Rust 上流の対応](https://github.com/unicode-rs/unicode-segmentation/commit/8a26b3e)・[ICU 70.1 の規則](https://github.com/unicode-org/icu/blob/release-70-1/icu4c/source/data/brkitr/rules/char.txt)

### 追加の入力と再現手順

次のコマンドは上記の `ucd` ディレクトリに公式の追加データを保存する。ダウンロード時のファイルを[入力ハッシュ](../benchmarks/unicode/spec_inputs.json)に照合する。

```sh
for rev in 39 41 43 45; do
  curl -fsSL "https://www.unicode.org/reports/tr29/tr29-$rev.html" -o "ucd/tr29-$rev.html"
done
for ver in 14.0.0 15.0.0 15.1.0 16.0.0; do
  for file in auxiliary/GraphemeBreakProperty emoji/emoji-data; do
    curl -fsSL "https://www.unicode.org/Public/$ver/ucd/$file.txt" -o "ucd/${file##*/}-$ver.txt"
  done
done
for ver in 15.1.0 16.0.0; do
  curl -fsSL "https://www.unicode.org/Public/$ver/ucd/DerivedCoreProperties.txt" -o "ucd/DerivedCoreProperties-$ver.txt"
done
for ver in 1.9.0 1.10.1 1.11.0 1.12.0; do
  curl -fsSL "https://static.crates.io/crates/unicode-segmentation/unicode-segmentation-$ver.crate" -o "ucd/unicode-segmentation-$ver.crate"
done
for tag in 70-1 72-1 74-2 76-1; do
  archive="icu4c-${tag%-*}_${tag#*-}-src.tgz"
  curl -fsSL "https://github.com/unicode-org/icu/releases/download/release-$tag/$archive" -o "ucd/$archive"
done
python3 benchmarks/unicode/specification.py ucd
python3 benchmarks/unicode/controls.py rust ucd rust.json
python3 benchmarks/unicode/controls.py cpp ucd cpp.json
```

この段階で一つの独立した仕様照合器を全方式に提供できる。照合器を Coctra だけの節約として数える根拠はない。次に調べる費用は、参照規則から実行用のネイティブ状態遷移を導き、既存の利用側が要求する状態の持ち方と公開 ABI まで維持するための初期費用と各改訂費。エージェントの反復比較は保留する。

## ネイティブ生成と互換性の判定条件

処理対象はスカラー列、非 NULL の状態を 0 で初期化して全境界を順に呼ぶ公開関数と、NULL 状態での各対の結果。規則の左文脈を既存の正規表現コンパイラで有限状態化し、同時に到達できる状態と次の文字属性から適用規則を選ぶ。状態・入力文字から次状態と境界を返す純粋関数までを Coctra の構造操作で作り、公開 C API のポインタの読み書きは固定アダプターで行う。文字の分類、状態遷移、公式試験、旧バイナリの呼び出しを独立に検査する。検証対象は一つの公開処理で、utf8proc 全体の移植完了には数えない。

標準どおりに生成した 4 版は旧利用側から各版の公式適合列に合格した。全スカラーを含む積状態では全版に上流との出力差があり、一般カテゴリ Cn を除く列だけに制限すると 4 版とも相違が消えた。例えば U+0600 U+2065 の末尾は、上流で結合、生成した標準版で分割となった。U+2065 は各対象版で未割当。この結果だけから任意の未割当文字の正しい扱いを推定できない。

次の検証で上流互換の仮説を一つに固定する。仕様の規則表を保ち、各版の Cn に限って入力属性を通常の Other（追加属性なし）に写す。全スカラーの任意長ストリームの到達状態と NULL の全属性対で旧上流と差がなく、既存適合列にも合格した場合だけ、この範囲での互換実装と判定する。標準版を残し、変更要求が既定の Unicode 規則と旧版との完全互換のどちらを求めているかを明示する。

再現は上記のデータと macOS arm64 の release ビルドを用いる。全分類・全遷移を通す構造操作と、旧 C 利用側を通す検査を別々に実行できる。 [生成グラフの規模と判定数](measurements/unicode-coctra-machines.jsonl)・[上流と生成標準版の積状態](measurements/unicode-coctra-abi.jsonl)

```sh
for ver in 14.0.0 15.0.0 15.1.0 16.0.0; do
  curl -fsSL "https://www.unicode.org/Public/$ver/ucd/extracted/DerivedGeneralCategory.txt" -o "ucd/DerivedGeneralCategory-$ver.txt"
done
python3 -m venv .unicode-env
.unicode-env/bin/python -m pip install interegular==0.3.3
cargo build --release --locked
.unicode-env/bin/python benchmarks/unicode/coctra_machine.py target/release/coctra ucd
.unicode-env/bin/python benchmarks/unicode/abi_equivalence.py target/release/coctra ucd utf8proc.git
```

全未割当スカラーを追加属性のない Other に写した互換版では、4 版すべてで **全スカラーの到達可能な遷移に出力差がなくなった**。非 NULL で連続呼び出しする場合は順に 525・525・882・882 遷移、NULL の独立した対は 225・225・324・324 対を照合した。旧利用側からの対応版公式テストの不一致も全版 0。これは初期状態 0 で開始する対象 API のスカラー列に関する挙動である。途中の不透明な状態整数を別版から継承すること、バイナリ内の全シンボルの互換性、他の API、安全でない外部ポインタや不正な Unicode 入力については検査していない。再現は直前の ABI 検査に `--unassigned-other` を加える。 [全 4 版の照合](measurements/unicode-coctra-compat.jsonl)

この結果から、機械に任せられるのは、適用する規則の版・未割当の扱いが決まった後の状態構成、構造操作、実行ファイル内の分類、境界ごとの旧版照合である。「Unicode 標準の既定動作と、上流の未割当時の動作のどちらを提供するか」は同じ公式試験を全て通っても定まらず、永続化すべき製品判断として残る。ここまでの生成は各規則版の新規 SPG を作った。既存の手編集を含む確定グラフの更新や、導入からのエージェント費用は未検証。

## 実行時性能の事前条件

最初に Unicode 16.0 の互換版を同じ公開 C 利用側で utf8proc 2.10.0 と比較する。ASCII の周期列、インド系の子音・結合記号、絵文字・地域指示記号、スカラー全域の固定シード列を別々に使い、データ生成とロードは計時の外に置く。各負荷で 8,192 スカラーを 256 周処理し、各周の先頭で状態を初期化する。全周の境界列を反映した 64 ビット値と境界総数を照合する。各方式・各負荷を 1 回暖機し、7 回ずつを固定シードで混ぜる。最適化した同じ利用側のループ時間中央値が各負荷で上流比 1.10 以下、プロセス最大常駐量中央値が 1.25 以下を通過条件とする。合成負荷の結果は別の実アプリの代表性能や入力トークンに換算しない。

旧ヘッダーの同一 C17 利用側で全 64 プロセスの境界総数とハッシュが負荷ごとに一致した。64 は 4 負荷 × 2 方式 ×（暖機 1 + 本計時 7）。中央値の時間比は ASCII 0.919、インド系 1.126、絵文字 1.125、全域 1.124。常駐量比は順に 1.011、1.000、0.989、0.857。最初のネイティブ実装は 3 負荷で時間の基準を満たさず、性能同等とは判定できない。再現は同じ環境で `benchmarks/unicode/runtime.py` に ABI 検査と同じ三引数を与える。 [全計時と合否](measurements/unicode-coctra-branch-runtime.json)

表の各区間を既存の分岐・代入に展開した標準版は、Unicode 版ごとに 16,782〜18,758 ノード、保存時 1.41〜1.58 MB になった。次は固定した整数値の集合を SPG のデータとして扱い、文字属性・遷移表の改訂を構造的な置換で伝えられる方式を検査する。候補の評価条件は、元の全分類・全到達状態・NULL の属性対・旧利用側を保つこと、同じ 4 負荷の性能基準、無関係なノードの ID と独立編集を保持した規則版更新である。この圧縮は保存サイズや編集量に対する仮説で、現段階ではエージェント入力の改善に換算しない。
