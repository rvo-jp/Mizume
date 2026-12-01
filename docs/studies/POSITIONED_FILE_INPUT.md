# 大きなファイルから必要な範囲だけを読む
<!-- authority: agent -->

末尾に置かれたフッターや索引が残りのデータの位置を示す形式では、入力を順に読むと、利用するデータが少ない場合も全体を読み込む。パスを指定して範囲ごとに開き直す方法では、処理中のパス置換によって別のファイルの範囲を組み合わせる場合がある。

`with_file_input` は通常ファイルを一度だけ開く。構造操作でスコープと読み取り範囲を結び付け、ファイル長と実読取りの上限を別々に保持する。コンパイラは、開いた入力への参照がスコープから出る編集を拒否する。引数別と実行全体の読み取り上限、および成功時にだけ宛先を置く既存の仕組みを範囲読取りにも適用した。 [構造操作とエラー条件](../PROTOCOL.md#同じファイルから指定範囲を読む)

## Parquetのメタデータを取り出す

`parquet-footer` は、先頭と末尾の固定長の領域を検査し、ファイル末尾の長さで指定されたメタデータだけを書き出す。NYC TLCの2025年1月・2月のYellow Taxi Trip Recordsで、C++の同一FDから読む対照と出力バイトが一致した。出力したメタデータを最小のParquetの外枠に組み直し、Arrow 24.0.0が原本から得たメタデータと一致することを確認した。 [アプリと検査範囲](../../apps/parquet-footer/README.md)・[NYC TLCの配布](https://www.nyc.gov/site/tlc/about/tlc-trip-record-data.page)・[Arrowのメタデータ読取](https://arrow.apache.org/docs/python/generated/pyarrow.parquet.read_metadata.html)

| 入力 | ファイル長 | メタデータ長 | Arrowのレコード数 | 経過時間中央値 Mizume / C++ |
| --- | ---: | ---: | ---: | ---: |
| 2025年1月 | 59,158,238 B | 11,212 B | 3,475,226 | 3.14 / 3.01 ms |
| 2025年2月 | 60,343,086 B | 11,211 B | 3,577,543 | 3.01 / 3.02 ms |

Apple M1で準備1回、本計測15回を実行順を交替して測った。経過時間には起動とファイルの置換が含まれる。CPU時間中央値は1月で1.96 / 1.91 ms、2月で1.95 / 1.89 ms。両方式で同程度の経過時間だった。Debian arm64で1月分を追跡すると、処理対象への `pread` は一つの記述子から4、8、11,212バイトの三回だった。 [対照の実装と再現手順](https://github.com/rvo-jp/Mizume/tree/d3e124cca6ba9c01966280cc4ad6335edb305bd9/benchmarks/files/positioned)・[各試行と読取り位置](../measurements/positioned-file-input/results.json)

### デコーダーを配置せずに行グループを事前点検する

行グループの件数とサイズを、データページを開かずにJSON Linesで報告するCLIを試作した。既存のフッター読取りから派生させ、Compact Protocolの可変長整数、構造体、リストなどの走査をSPGに置いた。フッター8 MiB、32段の入れ子、32,768グループを上限にし、原本で宣言された行数の合計とフッター末尾を照合してから出力を確定する。圧縮サイズの省略は明示ゼロと区別する。 [構築・確認手順](https://github.com/rvo-jp/Mizume/tree/3a119a3434b358bad9a3dce1d10048cbbc38c542/benchmarks/files/parquet_row_groups)

macOS arm64とDebian arm64で、NYC TLCの月次二本、四つの別の互換性資料、17グループの生成ファイルをDuckDBとArrow C++で照合した。二つの月次は合計7,052,769行、8グループ。独立に確認した65条件のうち、58件は診断を返して旧出力を保った。エミュレーションしたDebian x86_64でも実データ6本の出力ハッシュと65条件が一致した。Debian arm64では、1月分約59 MBの入力に対して同じ記述子から4、8、11,212バイトを読むことを確認した。実行時にはOSの標準ライブラリだけをリンクする。 [ファイル、採点、読取り位置](../measurements/positioned-file-input/parquet-row-groups.json)

試作の検査はフッターの取り出した情報に限り、スキーマ全体やページ、デコーダーの実際のメモリ使用量は検証範囲外。Arrowを配置できる工程では既存のメタデータ読取も使える。試作を研究枝に固定し、同じ可変長整数の処理が別形式でも使えるかを次に確認する。

## Parquet一か月分を集計して報告を確定する

NYC TLCの2025年1月の黄タクシー記録から、Arrow C++ 24.0.0で四つの行グループすべての乗車地点 `PULocationID` を読んだ。最大65,536行ずつ値とNULLのビットマップを借り、Mizumeで検査と集計を行う。集計状態は266個の符号なし64ビットの数。バッチ内の全行と桁あふれを確認してから次の状態を出力する。IDの1～265を数え、264、265とNULLは区別する。C++のドライバーは読取り完了とクローズを確認し、同じディレクトリの一時ファイルから完成済みCSVへ原子的に置き換える。 [構造操作と再現方法](https://github.com/rvo-jp/Mizume/tree/ec8495f1444845fea0874cbcd727af9aab95b346/benchmarks/native/parquet_zone_count)・[NYC TLCのゾーン表](https://d37ci6vzurychx.cloudfront.net/misc/taxi_zone_lookup.csv)

macOS arm64とDebian arm64で、3,475,226行と261地点の件数が独立にParquetを読むDuckDBのSQL集計と一致した。型付きの空ファイル、NULLを含む1行ずつの処理、最終バッチの契約外値、正常な8行の後の対象ページのCRC不一致、書込み上限で一時ファイルが失敗する場合を試した。失敗では旧報告を保ち、正常な置換中に別クライアントから読んでも完全な旧版か新版を得た。集計ライブラリの発行条件11件に加え、実行時のC ABIを5条件で独立に確認した。 [全結果とロードしたライブラリのハッシュ](../measurements/arrow-batch-lifetime/parquet-zone-count.json)

同一のドライバー・Arrow・報告の確定処理で集計だけをC++に置き換えた比較は、macOSで31.13対29.26 ms、Debianで20.63対19.13 msだった。順序を交替した11回ずつのCLI全体の中央値。研究版の対象は選択列で、読まない列の整合性、Arrowの内部メモリ全体の上限、電源断後の耐久性は評価していない。現在のSPGで管理するのはバッチ内の意味と状態更新で、Arrowの反復とファイルの確定はホスト側にある。

### バッチの反復・終端判定と解放をSPGで扱う

同じ月次集計で、Arrow C Streamから一件ずつ受け取り、正常EOF、宣言行数、採用する集計領域、読取り資源の解放結果をSPGで判定する経路を作った。空バッチはEOFと区別する。固定したCブリッジはArrowの配列を借り、その呼出しの間に集計用SPGを実行し、配列を解放する。ファイルを開く処理とCSVの確定はC++側で行う。実際のメモリ確保とバッファの寿命は、取り込むArrow C Data Interfaceの契約に依存する。 [構造、Cブリッジ、再現手順](https://github.com/rvo-jp/Mizume/tree/7a2077e1a006076381f409429c305e1f4a6b638c/benchmarks/native/parquet_stream_scope)・[Arrowの結果の寿命](https://arrow.apache.org/docs/format/CStreamInterface.html#result-lifetimes)

両環境で月次CSVと既存異常系16項目を照合し、発行時に13条件を確認した。独立した小さなArrow提供元で、空バッチ、前後の宣言行数違い、読取りとクローズの失敗、別の型、短い報告領域を含む7条件を調べた。読取り回数、クローズの呼出し数、ストリームの解放を確認した。集計CLIの中央値は、macOSでSPGが反復する経路32.10 ms、従来のホスト主導32.56 ms、C++集計30.16 ms。Debianでは順に20.90、20.89、19.09 msだった。 [同一ライブラリでの比較](../measurements/arrow-batch-lifetime/parquet-stream-scope.json)

試作は研究枝に残した。外部コードに条件のある操作とCの橋渡しが増え、機能や実行時間で通常経路を置き換える必要は確認できなかった。同じ借用処理が複数の依存先で繰り返される場合に、宣言から生成する橋渡しの範囲と、Kernelで管理すべき範囲を比較する。

### 符号付き金額を整数セントで集計する

同じファイルの乗車地点と支払総額を投影し、格納されたbinary64の正確な有理数をセントへ丸めた。半セントは偶数側に寄せ、NULL件数は別に数える。金額の非有限値や符号付き64ビットの範囲外は拒否した。値とビットマップを列ごとに借り、Mizumeの既存の整数とレコードを使って丸める。累計には符号付き128ビットを二つの64ビット語で表し、入力行数の上限を照合する。バッチを変えても、全行を読み切る前に不正があった場合は旧報告を保つ。 [構造操作と再現方法](https://github.com/rvo-jp/Mizume/tree/39e92fab0e405de9b8b28f1032276090bc0d0a0d/benchmarks/native/parquet_cents)

macOS arm64とDebian arm64で、負の金額63,037件を含む月次3,475,226行の報告が、DuckDBとPythonの整数比による計算とバイト単位で一致した。合計は8,900,502,680セント。数値変換の77,848ビットパターン、互いに異なる非ゼロのNULLビット位置、符号付き64ビットを超える正負の合計、遅い位置の非有限値と書込み失敗を確認した。発行条件は36件。 [入力、ハッシュ、採点](../measurements/arrow-batch-lifetime/parquet-cents.json)

同じCLI、Arrow、借用範囲、丸め方針、ファイル確定を使うClang `-O3` のC++対照に対し、11回ずつの中央値はmacOSで51.75対59.36 ms、Debianで47.03対53.99 msだった。結果はこの入力と設定に限る。符号付き金額を表現するためのコンパイラ変更は行わず、別のアプリでも同じ換算が必要なら数値モジュールとしての共通化を検討する。

Debian x86_64のエミュレーション環境でも、発行した数値ライブラリで同じ77,848入力とNULLの位置を照合した。Arrow C++と独立デコーダーはこの環境で起動または実行できなかったため、x86_64の確認範囲は数値のABIに限る。 [数値部分だけの再現手順](https://github.com/rvo-jp/Mizume/tree/984273566b19d6b1fc854aad27d5150a132266b2/benchmarks/native/parquet_cents)

## ファイルを読み続ける条件

4 GiBを超える位置に内容を持つ二つのファイルを作った。第一範囲を読んだ後に入力パスを別のファイルへ置き換えても、第二範囲を最初に開いたファイルから読み、宛先を更新した。開いたファイルを途中で切り詰める対照では、第二範囲が途中で終わると終了値74で処理を止め、以前の宛先を保持した。既存の引数別、入口共通、一回ごとの上限も同じ実行で試した。名前付き入力を開くとき、閉じた標準入力をそのファイルで埋めないことを、ローダー起動後に記述子を閉じる試験で確認した。 [名前と内容を変える試験](../../benchmarks/files/test_file_input_ranges.py)・[記述子の試験](../../src/lower/tests.rs)

この仕組みはパス置換の間も同じファイルへの参照を保つ。同じファイルへの並行上書きを含めて内容を固定する運用では、公開後のファイルを不変にするか、別のスナップショットを渡す。

## PNGを持つPMTilesへ適用する

Protomapsの30,543,645,671バイトの地形アーカイブから、対象に必要な三範囲の計104,627バイトを同じETagで取得した。同じ位置に配置する部分再現で、30,543,560,756バイト地点の84,915バイトをMizumeの範囲操作で読み、`png-export` の検査を経た元バイトが公式の `pmtiles tile` に一致した。他の範囲は穴のままとし、全アーカイブを取得した場合との違いを記録した。 [元のデータ](https://docs.protomaps.com/pmtiles/openlayers#using-with-a-bundler)・[範囲ごとのハッシュ](../measurements/positioned-file-input/results.json)

研究枝では、索引を読むCアダプターを使い、一つのファイルから実行時にPNGの位置を選んだ。30.5 GBの部分再現では別の索引を経由し、ボストンの小片ではルート索引から直接選んだ。両方とも公式ツールのPNGと一致した。ルートとリーフのgzipをPythonのgzipと照合し、展開上限ちょうどで成功、1バイト足りない場合に旧出力を保持することを確認した。

発行条件を追加した対照では、外部C呼び出しのファイル効果をKernelが確定できず、`output_commit_unknown_effect` を返した。実地の試作は抽出結果を私有ファイルに保持し、`png-export` の成否も見た後で宛先を置き換えた。選択したタイルの欠落、索引のCRC違反、範囲の切り詰め、PNGのCRC違反で以前の宛先が残った。 [試作と固定データの取得方法](https://github.com/rvo-jp/Mizume/tree/9c714dee20e07400a8e425836beaf236b8d88ee2/benchmarks/files/pmtiles_directory)・[二つの実データと異常時の観測](../measurements/positioned-file-input/results.json)

### ファイルを直接開けないデコーダー

同じデコーダーを、ホスト関数のないWebAssemblyに組み替えた。ホストが通常ファイルと範囲を管理し、デコーダーには選んだバイトだけをコピーする。デコーダーが返したアーカイブの範囲は元の宣言と照合し、相対位置が対応範囲から外れたら拒否する。正しい座標を返したかは引き続き公式ツールとの照合で確かめる。Apple M1とDebian arm64で、ルート・リーフ両方の実データのPNG出力と一致した。Apple M1ではインポート、開始関数、燃料、出力サイズと転送アドレス、範囲、FIFOの拒否例も実行した。 [試作と再現手順](https://github.com/rvo-jp/Mizume/tree/0d7c397e619d9fa0dba44fb6ce4ee9f4e280bc1e/benchmarks/files/closed_wasm_provider)

Apple M1で11回ずつ測った選択の経過時間中央値は、リーフ経由でネイティブ2.88 ms、隔離版3.89 ms、ルートで2.74 msと3.30 msだった。ネイティブ版は私有ファイルに発行し、隔離版は標準出力を同じ種類のファイルにリダイレクトする。この差には発行方法と起動の違いが含まれる。隔離版はホストとモジュールの計約2.47 MB、ネイティブ版は約73 KB。ファイル効果を型付きの実行境界から確かめる候補として試作を残す。現在の利用工程は既存の二段階の発行で実行できるため、Mizumeの配布やKernelの依存関係に実行エンジンを加える判断は保留した。 [測定と拒否条件](../measurements/positioned-file-input/results.json)

### ヘッダーと索引の選択をSPGへ移す

Parquet試作の可変長整数読取を再利用し、PMTiles v3のヘッダーと索引の選択をSPGで表した。索引の四列を少数のカーソルで走査し、訪れた索引では選択外の範囲も各宣言区画に収まることを確かめる。gzip展開は固定したzlibを使い、そこが唯一のCインポートとなった。発行条件13件を通し、生成ヘッダーと外部の型も照合した。 [構築・再現手順](https://github.com/rvo-jp/Mizume/tree/c88685bb6f665f45387a4b4a1fb859b80a9e3d6f/benchmarks/files/pmtiles_graph_directory)

macOS arm64とDebian arm64でBostonのルート直結とTerrariumのリーフ経由のPNGが公式ツールと一致した。選択した項目が正しくても、後続の項目の範囲が区画外なら試作は以前の出力を保った。同じ入力をmacOSの旧C版で処理すると、PNG検査を通過して出力を置き換えた。リーフのCRC違反でも旧出力の保持を確認した。 [比較と成果物のハッシュ](../measurements/positioned-file-input/pmtiles-graph-directory.json)

圧縮展開のファイル作用は引き続き外部にあり、最終宛先の確定には私有領域での抽出とPNG検査を使う。未訪問の索引や親子間のTile IDの範囲、区画同士の物理的な分離は検査対象外。区画内の確認を旧C版に追加する方式との開発費や実行時間は計測していない。

### 二形式で同じ型付き整数の読取を使う

一つのULEB128モジュールから、成功、非最短形式、打切り、桁あふれを型付きで返す。Parquetは最短形式を要求し、PMTilesは復号可能な非最短形式も受け取る。二つのアプリが関数と結果の型・項目を名前で取り込み、macOS arm64とDebian arm64でそれぞれの実データと境界条件を照合した。既存4数値モジュールの固定値は一致した。 [共有した型と再現方法](https://github.com/rvo-jp/Mizume/tree/0dac7ef1bd8de3704f804ce3b209d9c080bfd39b/benchmarks/files/parquet_row_groups#共有モジュールの検証)

承認した固定値のままモジュールの宣言を変えると、双方の発行で拒否された。正規の改訂では重複した終了フラグを取り除き、モジュール単体の11例を再検証した。旧版を指定した `update_module` と発行で、両アプリの入口、呼び出し側の構造、保持条件を維持した。macOS arm64では実ファイルの出力が一致し、生成した実行ファイルも改訂前と同じだった。試作は研究枝に置き、製品側で利用が生じてから標準ライブラリへの統合を判断する。 [版固定、再発行と照合](../measurements/positioned-file-input/shared-uleb128.json)

### 両工程の成功後に宛先を置き換える

同じ抽出器と `png-export` で、私有領域を介す方式と検査器が宛先へ直接保存する方式を比べた。macOS・GNU/Linuxのarm64で、BostonのルートとTerrariumのリーフから得たPNGはどちらの方法も公式ツールと一致した。

完全なPNGを送ってから抽出側が41で失敗した場合、パイプを最終宛先の `png-export` に直接つなぐと、検査器は0を返して旧出力を置き換えた。抽出側を待ってから検査を始めても、検査器が保存した後にその外側の工程が42で失敗すると、直接保存では旧出力を失った。現在の方式は両方で旧出力を保った。既知のPNGを使ったパイプの対照も、私有の出力先と両工程の終了値を照合すれば、双方の失敗後に旧出力を保ち、双方の成功後にだけ置き換えられた。 [対照と再現方法](https://github.com/rvo-jp/Mizume/tree/e01faeb706d0a75ed5cecea016577ca95560aaa3/benchmarks/files/pmtiles_graph_directory#verify-process-completion-before-replacing-the-destination)・[実行結果](../measurements/positioned-file-input/validated-output-handoff.json)

親が最終宛先を所有し、必要な工程の完了を確認して確定する方式を維持する。パイプの対照には既知のPNGを使い、現在のPMTiles抽出器は名前付き出力のまま。私有領域は協力する工程の出力を保留する。デコーダーのファイル権限を制限する用途には、ホスト関数を持たないWasmなど、別に権限を制御できる方式が必要になる。その要求を持つ製品が出た時点で、gzip展開だけを隔離した対照を実施する。

### 地図座標からPNGを取り出す

試作に `INPUT OUTPUT Z X Y` の入口を加えた。既存の数値パーサーで座標を読み、ファイルを開く前に関数がズームと座標範囲を検査する。Hilbert順のIDを既存のSPG演算で計算し、索引選択を再利用した。独立した逆変換と、ズーム0〜7の全21,845座標およびズーム8〜31の1,583座標をmacOS・GNU/Linux arm64で照合した。座標関数のSPGは一致し、抽出器のSPGで異なるのは対象環境の固定zlibアーカイブのハッシュだけだった。 [PMTilesのTileID規則](https://github.com/protomaps/PMTiles/blob/main/spec/v3/spec.md#tileid)

一つのコマンドで抽出、PNG検査、最終宛先への置換を実行し、二つの実データの出力を公式ツールと照合した。座標範囲、CRC、宛先の別名、検査後の異常終了とタイムアウトを含む13件で旧出力を保持した。親コマンドはPythonと信頼した二つのネイティブ実行ファイルを使う。試作は研究枝で利用でき、公開添付への組み込みは別環境で入手から再現した結果を基に判断する。 [取得と再現方法](https://github.com/rvo-jp/Mizume/tree/cca86acd5bc89d45de72c3af5c810582d5fbe972/benchmarks/files/pmtiles_graph_directory#extract-a-tile-with-z-x-y)・[成果物と観測](../measurements/positioned-file-input/pmtiles-coordinate-extract.json)

## 検証した環境

macOSとDebianのarm64・x86_64で同じ32アプリを発行し、各環境で保存条件446件を通した。x86_64はRosettaを使用した。macOS arm64でRustの100件、ほかの三環境で対象を絞ったPythonの93件が通った。位置指定読み取りの四つの試験はメモリと未定義動作の検査を有効にしたランタイムでも通った。

macOS arm64のPython全557件は、初回にLZ4の候補選択だけが未判定となった。二回目は同項目を通ったが、既存の置換・証明・Cの結果記録に関わる五項目が失敗し、うち一件は実行期限を報告した。両回で失敗した項目だけを集め、更新前と更新後から別々に作った処理系で動かすと、どちらも全6件が通った。二回の全回帰の結果と別に記録し、失敗の頻度や原因は確定していない。 [処理系の版と検証結果](../measurements/positioned-file-input/results.json)
