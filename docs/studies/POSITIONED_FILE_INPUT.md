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

#### PyArrowが所有する列を直接渡す

公開v0.11.0で発行した既存の集計ライブラリに、PyArrowが持つCPU上の値とNULLビットマップを同期呼出しで直接渡した。macOSとDebianのarm64で、NYC二か月の報告が独立採点に一致した。NULLを含む二つの配列をオフセット9と13で切り出し、PyCapsule経由でPyArrowへ渡し直した。バッファのアドレスを保ったまま集計でき、同じカプセルの再利用は拒否された。 [固定ソースと手順](https://github.com/rvo-jp/Mizume/tree/60474a56a7ad04bac6bc4a0ced9ed732aadb71a1/benchmarks/native/parquet_cents#borrow-the-columns-directly-from-pyarrow)・[成果物と各月の報告](../measurements/arrow-batch-lifetime/python-borrowed-cents.json)

元のNULLビットマップ全体を渡した初回試作は、切り出した行数に対応する範囲が合わず拒否された。ポインタを必要なバイトまで進め、残りのビット位置と正確な長さを渡すと、同じメモリを借りたまま処理できた。現在はPython側がその範囲と所有者の寿命を組み立てる。Arrow C Data Interfaceではバッファをポインタで渡し、実際の容量は提供者が保証する。 [Arrowのカプセル](https://arrow.apache.org/docs/format/CDataInterface/PyCapsuleInterface.html)・[バッファの契約](https://arrow.apache.org/docs/format/CDataInterface.html#c.ArrowArray.buffers)


#### Arrowの所有権をPython拡張で受け取る

CPython拡張にMizumeの検証済み集計アーカイブを静的にリンクし、提供元の `__arrow_c_array__` から型と配列を受け取った。配列ごとの値・NULLの位置を照合し、提供元の解放処理を呼ぶ。Python側は信頼する提供元の2列を渡せばよく、ポインタや各バッファの長さを組み立てない。提供元が宣言した実容量とCPUメモリの寿命は、引き続きArrowの契約による。 [構造と再現手順](https://github.com/rvo-jp/Mizume/tree/09f87a57ec3791a9c346f085d816dd2d0acd5275/benchmarks/native/arrow_cents_python)

macOSとDebianのarm64で、NYC二か月計7,143,597行の報告がDuckDBとPythonで独立に求めた報告とバイト単位で一致した。所有者の取得後に別の列が失敗する場合、独立したNULLオフセット、取得済みカプセルの再利用、反復中断を含む12条件を照合した。65,536行を受理した後、次のバッチで非有限値が出る場合は発行済み報告を保った。macOSでは同じABI3拡張をCPython 3.11の独立した提供元でも読み込み、集計値と解放回数を確認した。どちらの対象でも拡張自体はArrowライブラリを動的リンクしない。 [成果物、照合条件、報告のハッシュ](../measurements/arrow-batch-lifetime/owned-arrow-python.json)


#### Python工程に導入し、旧利用側を維持して更新する

Mizumeの集計を静的に組み込んだ `mizume-arrow-cents` を、macOSとGNU/Linuxのarm64向けのCPython wheelにした。CPython 3.11と3.13のそれぞれで、ローカルのwheelを `pip` で導入した。利用側にはコンパイラ・開発ヘッダー・リポジトリが不要。PyArrow未導入の環境でもnanoarrow 0.9.0から標準のArrowカプセルで入力でき、金額は正確なPython整数で返る。 [初版の固定ソース](https://github.com/rvo-jp/Mizume/tree/a7524667e9efbf457e80979af0a6436749421ae7/benchmarks/native/arrow_cents_python)

0.2.0では名前付きのArrowレコードバッチをそのまま反復できる入口を追加した。利用側の列検索・並べ替え・二列の組み立てを省き、必須列をバッチごとに照合する。初版と同じ集計SPGから各環境で36条件を再確認し、4環境で0.1.0から順に導入して、同じ旧クライアントと新入口を確認した。macOSとDebianでは導入済みのwheelに実二か月の表全体を渡し、7,143,597行の報告が独立採点と一致した。途中の型違い、必須列の欠落、解放なども確認した。既存のParquetドライバーは通常メタデータ付きの列を従来の経路で扱う。 [改訂版の固定ソースと再現手順](https://github.com/rvo-jp/Mizume/tree/81830342d6113397297eeb13c3033d0dd867f7db/benchmarks/native/arrow_cents_python)・[両版の成果物と確認範囲](../measurements/arrow-batch-lifetime/arrow-python-wheel.json)

組み込み先の標準手段で部品を導入・更新できることを確認した。名前付き入口はCPU上の特定二列とデータ所有権の契約に限る。ソースは研究枝に固定し、共通の配布工程は別部品でも同じ手順が必要になったときに評価する。

### 入力の版と集計結果を一緒に受け取る

NYC TLCの2024年12月と2025年1月で、2025年から追加された `cbd_congestion_fee` があっても、選択する二列を同じ型で読めた。利用側が承認した月とSHA-256を渡し、一致した私有スナップショットから集計した。月、承認ハッシュ、集計規則のIDとCSVを一つのJSONに保存した。利用側の比較は、承認済みの月・ハッシュの組と信頼した集計器を前提にする。 [NYC TLCの配布と列追加](https://www.nyc.gov/site/tlc/about/tlc-trip-record-data.page)

macOSとDebianのarm64で、二版の計7,143,597行についてDuckDBとPythonの整数比で求めたCSVと一致した。同じ行数の別入力は読取り開始前に拒否し、承認後に元パスを差し替えても私有スナップショットから集計した。最終行が異常なら旧報告を維持し、置換前から開いていた読者は旧版を読めた。

同じArrowとJSONの確定処理を使うC++集計器とPythonの照合対照でも、すべての出力と拒否条件が一致した。承認から発行までの中央値は、macOSの二版でMizume 173.5・181.6 ms、対照147.2・143.3 ms。DebianではMizume 144.1・144.8 ms、対照123.7・122.8 msだった。差には入力の照合とステージングも含まれる。既存のコンポーネントを組み合わせて成立したので、利用の再現方法とともに研究枝へ残す。 [固定ソースと手順](https://github.com/rvo-jp/Mizume/tree/ff76f5c390a590d1749017108d417dabdd27562f/benchmarks/native/parquet_cents#hand-off-the-input-identity-and-report-together)・[測定値と成果物](../measurements/arrow-batch-lifetime/parquet-monthly-handoff.json)

### SQLiteをまたぐ符号付き64ビットの値

承認済みの二か月のParquetから求めた合計と、それぞれの最初の負額をSQLiteへ格納した。整数の取得に32ビットAPIを使うと、10,388,978,646セントが1,799,044,054に、8,900,502,680セントが310,568,088に変わった。SQLiteは取得時に型を変換できるため、取得前に格納クラスを検査した。 [SQLiteの取得時の規則](https://www.sqlite.org/c3ref/column_blob.html)

公開v0.10.0のバイト受け渡し、Cに表示を委ねる版、符号付きの値を保持する試作をmacOSとDebianのarm64で比較した。三方式とも月次値、負値、符号付き64ビットの両端、正負の `2^53 + 1`、NULL・REAL・TEXT・BLOBの拒否で一致した。CLIのグラフは順に92、74、66ノードだった。 [入力と観測値](../measurements/positioned-file-input/sqlite-signed-boundary/results.json)

試作では値をMizume内で比較し、Cを通じてSQLiteのバインドと取得を往復できた。外部のC利用側から11整数の121組を照合し、引数をレコードにまとめて保存例を継承した。GNU/Linuxの標準C `int64_t` とSQLiteの既定の `sqlite3_int64` はCの宣言型が異なり得るため、接続には薄いCアダプターを使った。 [SQLiteの型定義](https://www.sqlite.org/c3ref/int64.html)・[試作と再現](https://github.com/rvo-jp/Mizume/tree/ba6c4523942523068d6f86b1c4df88f4602e217d/benchmarks/native/sqlite_signed_boundary)

表示だけであれば公開版と共通C実装で成立した。符号付きの値を複数の処理に渡して検査できる利点と、型を導入するとFFI・保存例・構造変換に対応が必要になる費用を確認した。今回は研究枝へ記録し、Mizume内で値を組み合わせる用途が増えた時点で採用を再評価する。ノード数は表現量の差で、開発費や実行性能は計測していない。


#### SQLiteのSQLから精度を保って集計する

既存のSQLiteシェルへMizume製の静的部品を組み込んだ拡張を読み込ませた。SQLiteがSQLを評価し、Cアダプターが格納クラスと接続内の状態を管理する。SPGはREALの正確なbinary64を整数セントへ丸め、グループ内の累計を符号付き128ビットで保持する。SQLに整数を返すときは最終値だけを符号付き64ビットへ変換する。SQLiteが渡すNULLはそのまま扱い、SQLiteが先にNaNをNULLへ変換した場合は元の値を識別できない。 [実装と再現](https://github.com/rvo-jp/Mizume/tree/8de813b94fc8217b2e8a18a20457d8ce6ee7a274/benchmarks/native/sqlite_cents_extension)・[SQLiteの拡張](https://www.sqlite.org/loadext.html)・[集計の状態](https://www.sqlite.org/c3ref/aggregate_context.html)

macOSとDebianのarm64で、同じSQLite、Cアダプター、SQLを使うC++対照を含め、NYC二か月の7,143,597行を集計した。地点別の報告と、利用側が別に指定した二地点の返金集計がDuckDBと整数比の独立採点に一致した。途中の合計だけが符号付き64ビットを超える対照では、組込みの `sum` は加算順によって失敗し、Mizume版、C++版とSQLiteの `decimal_sum` は順序によらず同じ結果を返した。最終結果の桁あふれはSQLエラーとなり、先行する行がシェルへ届いていても、検査用の発行処理は旧報告の内容とinodeを維持した。

同じDBを読み取り専用で開いた二接続に、スカラー版と集計版を別々に読み込ませた。集計版の追加中も旧版の照会を継続でき、同じ問い合わせは新しい接続でも一致した。既存ホストの中で二つの版を使えることを確認し、集計の標準化と総コストの比較は、実際の利用先に固有の要件がある段階で判断する。 [環境、成果物、出力の照合](../measurements/positioned-file-input/sqlite-signed-boundary/extension.json)

#### Parquetの直接読取りとSQLiteの事前取込を比較する

同じ月の三列をSQLiteへ取り込み、返金と一時間の照会向けに索引を作ると、最初の準備にmacOS・Debianで5.4〜7.9秒、保管に191〜201 MBを要した。二か月の元Parquetは59〜62 MB。接続を開いた後の七回の照会では、索引付きSQLiteで0.26〜0.92 ms、DuckDBで直接読み、選択行をPythonの整数比で換算する経路で30.8〜48.1 msだった。この比較ではデータの読取り方と換算の実装が異なる。入力量の承認SHA-256と索引作成は照会時間から別に記録した。 [実測と対照](../measurements/positioned-file-input/sqlite-signed-boundary/scan-cache.json)・[再現手順](https://github.com/rvo-jp/Mizume/tree/98d30b20407a0d2d93aeb1cfe27fbc635914784a/benchmarks/native/sqlite_cents_extension#compare-direct-reading-with-an-indexed-cache)

Parquetのメタデータでは返金の条件で除外できる行グループは二か月計0/8。必要な二列の圧縮サイズはそれぞれ約8.8 MB、8.4 MBだった。1月10日の一時間の条件では4群のうち2群を除外できる。これは列の圧縮サイズと統計による見積もり。SQLiteの既存利用者が事前取込を避ける必要が生じたときに、仮想表が既存の直接読取りや索引付きキャッシュより適するかを確かめる。 [SQLiteの仮想表](https://www.sqlite.org/vtab.html)


### 負と正の時刻を同じ区間で比較する

USGSの公開地震カタログは、1970年より前のイベント時刻を負のエポックミリ秒で表す。1900年から1971年末までの採点データは269件で、負の値が262件。符号付き32ビットの範囲を超える実入力を両側に含む。試作の `epoch-window` は行とコマンドラインの両方で同じ符号付き十進解析を呼び、指定区間に入る行を保存する。 [USGSの時刻仕様](https://earthquake.usgs.gov/data/comcat/data-eventterms.php#time)・[試作と再現](https://github.com/rvo-jp/Mizume/tree/2951244d8e245bcca8617cde3e6928dffd862508/apps/epoch-window)

macOSとDebianのarm64で、符号付き型のCLI、既存の `size` を順序を保つ値に写す公開v0.11.0の対照、Pythonの整数による採点が、区間内の26行すべてで一致した。両CLIは範囲外の値が後から現れると旧ファイルを保つ。Cから呼ぶ比較でも実データと729通りの境界が一致した。SMTは符号付き比較と偏らせた符号なし比較の全ビット同値性を確認し、数値のビットをそのまま符号なしで比較する変更には反例を示した。 [入力、実行ファイル、証明・反例](../measurements/positioned-file-input/signed-timestamp-window.json)

下限の位置へファイルの容量値を置く変更を試すと、`i64` 版は実行前に型違いを返した。二つの用途で同じ `size` を使った対照はその構造変更を受理した。SQLiteへの受け渡しに加えて、時刻の解析と比較にも符号付き型が役立つことを確認した。試作は比較と明示的なビット変換が中心で、算術を含む一般的な利用や開発費は今後の評価に残る。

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

ZIP64とPNG・MVT両版のPMTilesは、固定幅の読取りを標準モジュールの `little_endian` に集約した。既存の4バイト読取り二回を使い、形式固有の位置と上限の検査は利用側に残した。保存上のノード数は四ファイルの合計で104減った。両arm64でMBTAとDINOv2のZIP、BostonとTerrariumのPNG、ZCTAの属性報告を再現した。MVTがCへ公開する二つの位置読取りも、非整列の80バイト入力と不足する全長0〜79を照合した。 [8バイト読取りの契約](../../stdlib/README.md#little_endian)

### 両工程の成功後に宛先を置き換える

同じ抽出器と `png-export` で、私有領域を介す方式と検査器が宛先へ直接保存する方式を比べた。macOS・GNU/Linuxのarm64で、BostonのルートとTerrariumのリーフから得たPNGはどちらの方法も公式ツールと一致した。

完全なPNGを送ってから抽出側が41で失敗した場合、パイプを最終宛先の `png-export` に直接つなぐと、検査器は0を返して旧出力を置き換えた。抽出側を待ってから検査を始めても、検査器が保存した後にその外側の工程が42で失敗すると、直接保存では旧出力を失った。現在の方式は両方で旧出力を保った。既知のPNGを使ったパイプの対照も、私有の出力先と両工程の終了値を照合すれば、双方の失敗後に旧出力を保ち、双方の成功後にだけ置き換えられた。 [対照と再現方法](https://github.com/rvo-jp/Mizume/tree/e01faeb706d0a75ed5cecea016577ca95560aaa3/benchmarks/files/pmtiles_graph_directory#verify-process-completion-before-replacing-the-destination)・[実行結果](../measurements/positioned-file-input/validated-output-handoff.json)

親が最終宛先を所有し、必要な工程の完了を確認して確定する方式を維持する。パイプの対照には既知のPNGを使い、現在のPMTiles抽出器は名前付き出力のまま。私有領域は協力する工程の出力を保留する。デコーダーのファイル権限を制限する用途には、ホスト関数を持たないWasmなど、別に権限を制御できる方式が必要になる。その要求を持つ製品が出た時点で、gzip展開だけを隔離した対照を実施する。

### 地図座標からPNGを取り出す

試作に `INPUT OUTPUT Z X Y` の入口を加えた。既存の数値パーサーで座標を読み、ファイルを開く前に関数がズームと座標範囲を検査する。Hilbert順のIDを既存のSPG演算で計算し、索引選択を再利用した。独立した逆変換と、ズーム0〜7の全21,845座標およびズーム8〜31の1,583座標をmacOS・GNU/Linux arm64で照合した。座標関数のSPGは一致し、抽出器のSPGで異なるのは対象環境の固定zlibアーカイブのハッシュだけだった。 [PMTilesのTileID規則](https://github.com/protomaps/PMTiles/blob/main/spec/v3/spec.md#tileid)

一つのコマンドで抽出、PNG検査、最終宛先への置換を実行し、二つの実データの出力を公式ツールと照合した。座標範囲、CRC、宛先の別名、検査後の異常終了とタイムアウトを含む13件で旧出力を保持した。親コマンドはPythonと信頼した二つのネイティブ実行ファイルを使う。 [取得と再現方法](https://github.com/rvo-jp/Mizume/tree/80f48a47e5fd883c7da5522bf9e89b47dc7dcfc8/benchmarks/files/pmtiles_graph_directory#reproduce)

macOSでは公開リポジトリを認証なしで取り直し、公開添付のv0.6.0処理系と、固定コミットから新たにビルドしたzlibを使った。抽出器・PNG検査器を再発行すると、両方のハッシュが一致した。実データと公式ツールは既に取得したものを再利用し、出力と13件の結果を再照合した。

GNU/Linuxではホストと作業ディレクトリを共有しないDebian arm64を用意し、同じ公開版と両アーカイブの入力もゲストで取得した。Terrariumは三範囲104,627バイトを取得し、BostonとTerrariumのPNGおよび13件の拒否結果は前回と一致した。GCCでzlibを再構築するとアーカイブのハッシュが変わり、抽出器のSPGを前回のLinux版と比べた差は、そのハッシュだけだった。

配布形態は固定した研究枝のソースと再現手順とする。現状の用途はローカルのPNG限定で、Pythonと二つのネイティブ部品を使う。技術プレビューの添付に加える費用は、その形で利用する工程が確認できた時点で評価する。 [成果物と観測](../measurements/positioned-file-input/pmtiles-coordinate-extract.json)

現行のPNG抽出器は、ベクトル版と同じ公開座標関数を取り込む。PNG側の重複定義135ノードを削除し、組み立てたPNG版は1,910から1,927ノードになった。無効な座標は従来どおりファイルを開く前に拒否する。取込み後も両arm64でズーム31の最大タイルIDと、実データのルート・リーフを照合した。 [共有関数の所在](../../stdlib/README.md#pmtilesのベクトルタイル)

### 単一のネイティブCLIでローカルのタイルを保存する

`pmtiles-tile` は以前の抽出器と検査器の処理を一つの実行入口で行う。最大2 MiBのタイルを所有バッファへ移し、入力のクローズ後に既存のPNGモジュールで確認する。最後の保存には、通常ファイルと新規名だけを許し、入力への上書きを拒否する構造操作を使う。この順番で、Pythonの親プロセスと二つの名前付き中間出力を省いた。gzip展開は固定zlibの一つのメモリ操作に残した。 [発行と実行](../../apps/pmtiles-tile/README.md)・[宛先の検査](../PROTOCOL.md#宛先を通常ファイルに限定する)

Terrariumの部分再現とBostonの抽出片で、macOSとDebianの各arm64・x86_64向け実行ファイルのPNGが公式Go CLIと一致した。x86_64はRosettaとQEMUの利用。Debian arm64のシステムコールで、30,543,645,671バイトの位置を持つTerrariumの入力から88,585バイト、Bostonから55,759バイトだけを読んだ。最初のメモリ版は、PNG解析器の一回の要求を32 KiBで区切った後に要求長を再評価し、65,536バイトのIDATを誤って拒否した。最大2 MiBの選択済みデータから要求した区間全体を借り、ファイル版と同じ終了状態を得た。

四環境で発行前に20例を検査し、別の実行で16条件を確認した。末端のリンクやFIFO、別名での入力上書き、末尾のCRC、2 MiBの境界、書込みの途中失敗を含む。Debian arm64で対象入力のクローズを失敗させた場合も、既存の宛先とそのinodeが残り、未作成の宛先は生成されなかった。

同じファイルからPNGを発行する交互計測では、Bostonの中央値はmacOSで3.57 msと51.99 ms、Debianで1.13 msと27.69 msだった。TerrariumはmacOSで3.53 msと51.85 ms、Debianで1.47 msと35.24 msだった。比較は単体ネイティブ版と、Pythonが旧抽出器と `png-export` を起動する既存の工程。両側でPNGのハッシュと最終宛先への確定を照合した。結果はこの工程の起動と中間出力を減らす効果を含む。 [条件・範囲・全測定](../measurements/positioned-file-input/pmtiles-native-local.json)・[独立検査](../../benchmarks/files/pmtiles_tile.py)

### 同じ版からHTTPSの三範囲を取得する

Terrariumの公開アーカイブを疎ファイルへ移さず、その場で座標 `9/511/0` を選択した。先頭の16 KiB、必要な一つのリーフ、選択したPNGの三範囲で、受理した本文は計104,627バイト。macOSとDebianのarm64で、公開URLから直接取得する公式Go CLIと同じPNGを発行した。座標変換・ヘッダー・索引選択は既存SPGをC ABIで発行し、取得と一時出力の確定はホスト、PNG検査は既存 `png-export` が担当した。 [固定ソースと手順](https://github.com/rvo-jp/Mizume/tree/ecd8239abd09b9d6e3e220efef92d5a5a1d02c36/benchmarks/files/pmtiles_graph_directory#read-one-approved-https-representation-directly)・[公式CLI](https://docs.protomaps.com/pmtiles/cli)

取得ごとに固定URL・強いETag・全長を使い、`If-Match` と応答の206・範囲・本文長を照合した。ローカルHTTPSで両環境とも22件を確認した。後半の版変更、サイズ不明の過量本文、期限切れ、5段目の索引、PNG検証や既知ハッシュの失敗などを含む。必要な全段階を通ったときだけ置換する。ETagは提供者の同一版を選ぶ条件で、今回のPNGは別途SHA-256も固定した。 [HTTPの条件付き要求](https://www.rfc-editor.org/rfc/rfc9110.html#name-if-match)・[応答と成果物](../measurements/positioned-file-input/pmtiles-https.json)

同じ範囲取得コードをMBTAの二つのZIPの `stops.txt` の取得でも使った。各版で受理した本文は413,869バイトと412,678バイトで、どちらの停留所表も承認済みのメンバーSHA-256と一致した。ZIPの版、表の整合性、PNGの整合性はそれぞれの利用側で確認する。二つの実データに使えた範囲取得は研究ソースで共有し、言語への追加は繰り返す制約が確認されたときに判定する。 [共同利用した取得コード](https://github.com/rvo-jp/Mizume/blob/eb284543126a723bb49f80ebc40acba38607d642/benchmarks/files/https_ranges.py)・[MBTAの再現](https://github.com/rvo-jp/Mizume/blob/c295ffbe7b45ac22f1eba63aac957b26fa07af8a/benchmarks/files/gtfs_calendar/catalog_member_http.py)

遠隔試作では、候補を書き換えて終了値0を返す検査器を使うと、実MBTAの20250521版を変更後のバイトで確定し、変更前のSHA-256を報告した。ローカルの全体検査、ローカルの選択メンバー検査、HTTPS取得で、検査器のコピーを承認値と照合し、正常終了後に候補のSHA-256を再確認してから置換する処理を共有した。macOSとDebianのarm64で実MBTA二版の結果が一致し、承認外の検査器と、承認値は合うが候補を書き換える検査器を使った場合に旧表を保持した。実行中は私有の作業領域への書き込みをこの工程が管理する。 [修正した固定ソース](https://github.com/rvo-jp/Mizume/tree/3dda0c89d7746b00ef934d88de30723eaaee6ed6)・[各環境の置換と照合](https://github.com/rvo-jp/Mizume/blob/3dda0c89d7746b00ef934d88de30723eaaee6ed6/docs/measurements/positioned-file-input/catalog-verified-publication.json)

### ローカルとHTTPSで同じ範囲選択を使う

試作では、ヘッダーと索引の解析結果を型付きレコードにし、次に読む範囲、現在の深さ、完了状態を一つのSPGの遷移にまとめた。応答に付けた開始位置と圧縮長が直前の要求と合わない場合や、完了後の遷移は拒否する。HTTPSの証明書、承認ETag、応答と転送予算の検査は既存ホストが担う。80バイトのC状態は試作用で、同期して呼ぶホストが実際の応答との対応を保持する。

両arm64で発行条件14件とHTTPSの独立条件23件を確認した。実Terrariumでは従来どおり3範囲104,627バイト、ローカル試料では同じ計画を127バイトのヘッダーから駆動し、Bostonは55,759バイト、Terrariumは88,585バイトを読んだ。選択したPNGが公式Go版の出力と一致した。ローカルの比較は選択バイトを対象とする。公開の単体CLIには既存のローカル実装を使う。 [固定した研究ソース](https://github.com/rvo-jp/Mizume/tree/7c3670c58640bf9363e96c12288fc6ac88cdb3b0/benchmarks/files/pmtiles_graph_directory#read-one-approved-https-representation-directly)・[読取範囲と結果](https://github.com/rvo-jp/Mizume/blob/7c3670c58640bf9363e96c12288fc6ac88cdb3b0/docs/measurements/positioned-file-input/pmtiles-typed-range-plan.json)

### ベクトルタイルの辞書から属性を発行する

実際のPMTiles v3で、gzip圧縮されたMVTの選択と属性の照合を試した。既存の範囲計画をMVT用に発行すると、全米郵便番号タイルは読めた。BostonのOpenStreetMap由来ベースマップでは、124,702バイトの索引が337,534バイト、61,374項目に展開され、従来の128 KiB上限を超えた。圧縮の上限と区間検査を維持し、MVT用の展開上限を512 KiBとした。配布済みのPNGと、研究枝の既存PNG計画の条件は変えず、後者は両arm64で同一のSPG・同一のライブラリを再発行できた。 [PMTilesの仕様](https://github.com/protomaps/PMTiles/blob/main/spec/v3/spec.md)・[試作と再現方法](https://github.com/rvo-jp/Mizume/tree/299c17c97cb80c8c79aded68ba02c9bcc8f46edf/benchmarks/files/pmtiles_vector_properties)

約140 GBのベースマップから受理したのは三範囲240,161バイト。C++のvtzeroに同じレイヤー内の辞書照合を委ね、出力では属性の型、欠落、64ビット値を区別した。macOSとDebianのarm64で、全米郵便番号の面積6,527行、Boston近辺の郵便番号79行、Bostonベースマップの標高84行、建物高さ8行、道路のトンネル属性386行がProtobufの独立採点と一致した。実値のある標高は7行で、欠落は77行。全米の面積には32ビットを超える値があった。 [実データ、範囲、出力](../measurements/positioned-file-input/mvt-properties/results.json)

辞書の範囲外、値型やレイヤーの曖昧さ、必須項目の欠落、gzipの不整合や上限超過、異常終了など21件で旧出力を保持した。単一のpacked属性列に限定し、Protobufで有効な別の反復符号化も診断付きで拒否した。形状の検査やMVT全形式の対応は今回の範囲に含めていない。同じレイヤーの辞書を使う保証は既存ライブラリの境界で得られたため、新しい借用型を追加しなかった。 [MVTの属性仕様](https://github.com/mapbox/vector-tile-spec/blob/master/2.1/README.md#44-feature-attributes)


#### 単体実行ファイルとC++への組込みを比較する

公開v0.10.0の構造操作でローカル用の `pmtiles-vector-properties` を発行した。入力の区間選択、SHA-256とUTF-8の照合、宛先の確定はSPGで行う。gzipの展開とMVTの辞書解決は、メモリだけを受け取る承認済みアーカイブを同じ実行ファイルにリンクする。C++側の書込みは4 MiB以内で、途中失敗では長さ0を返す。実行時にはシステムのC++ライブラリを使う。

macOSとDebian 12.15・13.7のarm64で、実データ5件、165,003バイトに展開する合成索引と、旧出力を保持した17件が一致した。実Bostonの再現ではLinuxで4回、計239,467バイトだけを読み、標高の84行が独立採点と一致した。検査付きの実行ファイルを発行する際は9例とファイル読取り上限を設定した。 [入力・出力・配布条件](../measurements/positioned-file-input/mvt-native/results.json)・[発行と再現手順](https://github.com/rvo-jp/Mizume/tree/f55e63de1b54239296f98c19c61eda418825009a/benchmarks/files/pmtiles_vector_properties)

既存のC++工程へ入れる場合は、同じSPGからの `.o` と `.a` を選べる。生成Cヘッダーを同じスナップショットに固定し、別にリンクした各C++クライアントで実Bostonの索引範囲と属性を照合した。入力には展開済みの索引と対応するタイルを渡した。`.a` は発行時に範囲選択の15例を確認し、`.o` と最終リンクは利用側の検証を使う。ローカルのファイル検証と置換まで含める用途には単体CLI、権限分離やHTTPSには別の取得・確定工程を使う。PNGの固定ノードIDを使った派生は研究経路として記録し、配布する共通の部品は実際の採用が見込める段階で組み立て直す。


#### 同じTLS接続から必要な範囲だけを受け取る

公開v0.10.1から範囲計画・圧縮タイルのSHA-256・UTF-8検査を静的ライブラリとして発行し、C++のlibcurl・zlib・固定vtzeroにリンクした。macOSとDebian 12.15・13.7のarm64で、公開ZCTAの二範囲24,387バイトと、約140 GBの公開Bostonベースマップの三範囲240,161バイトで、それぞれ同じ報告を得た。成功した各取得はTLS接続一つを使った。Debian 13のBostonの初回は15秒の転送期限に達し、30秒で再実行して通った。 [実装と再現](https://github.com/rvo-jp/Mizume/tree/2de518ba4250f5c163cf293393def70beaf0c230/benchmarks/files/pmtiles_vector_https_native)・[実測と成果物](../measurements/positioned-file-input/mvt-native/https.json)

応答を固定した両arm64の対照では、同じ実行ファイルで接続の再利用を切ると接続が1本から3本になり、受理した本文と84行の標高報告は同じだった。相手の証明書、不一致のETag・範囲・長さ、重複や非正規のヘッダー、転送の合計期限、CRC、SHAと出力失敗を含む19件で既存の報告を保った。Debian 12のlibcurl 7.88.1でも、確保した受信領域とコールバックによる制限で同じ結果を得た。ネットワーク相手の検証と取得はホストライブラリが担う。接続管理の効果を確認した測定で、処理系間の性能比較は行っていない。 [libcurlの接続数](https://curl.se/libcurl/c/CURLINFO_NUM_CONNECTS.html)

#### 一つのSPGからローカル版とHTTPS版を発行する

ローカル版は固定したPNGのノード配置への依存を除き、範囲計画、座標、SHA-256とUTF-8を一つの提供側SPGから、名前とモジュールの承認値で取り込んだ。HTTPS版は同じSPGから発行したCヘッダーと静的アーカイブにリンクする。まだ既存の承認済みzlibと数値パーサーの指定を取得するためにv0.10.0のタグを使う。 [発行手順と固定ソース](https://github.com/rvo-jp/Mizume/tree/3624dba6f997614bcfd3149e6a375d011005dda3/benchmarks/files/pmtiles_vector_properties#standalone-native-executable)

macOS・Debianのarm64で、ローカル側の構造編集に割り当てる開始IDを1から1001に変えても、組み立てたSPGと実行ファイルが一致した。提供側の19条件、ローカル側の9条件をそれぞれ発行前に確認し、実データ5件と旧出力保持18件が一致した。承認値を固定したまま範囲計画の内部関数を改変すると、macOSで `module_snapshot_changed` が返り、新しいSPGと実行ファイルは発行されなかった。ローカル側のID再割当てと、提供側のモジュール承認は別の境界にある。

同じSPGから発行した静的ライブラリとCヘッダーは既存のHTTPS版とバイト単位で一致した。両arm64の固定応答を使った検査では、宣言したタイル区画の外を指す索引を加え、ヘッダーと索引の二範囲で拒否して旧出力を保持した。通常は三範囲を受け取り、接続の再利用を切っても84行の報告は一致した。 [発行と独立した照合](../measurements/positioned-file-input/mvt-native/shared-planner.json)

ローカル版はv0.11.0の両arm64添付に収録した。展開したソースの通常の発行コマンドで、固定の提供側SPGと二つの承認アーカイブを取り込む。Debian 13.7の部分再現では約140 GBの論理入力から4回239,467バイトを読み、既存の84行の標高報告に一致した。提供側SPGからC向けに発行した静的アーカイブとヘッダーも、研究のHTTPS版で使った値に一致した。 [配布と検証](../RELEASE.md#v0110-の公開記録)・[共有するSPG](../../stdlib/README.md#pmtilesのベクトルタイル)

## 同じ入力から承認したZIPメンバーを発行する

`zip-member` は、ZIP32の中央ディレクトリと選択したローカルヘッダーを一つの入力から調べる。展開したバイトのCRCと承認したSHA-256は、入力のクローズ後に照合する。raw Deflateは固定zlibへ委ねる。末尾・索引・選択位置と確定の条件はSPGに記録する。ZIPの選択項目のために、行処理ごとの外部デコーダーを処理系へ追加する必要はなかった。 [実行と対応形式](../../apps/zip-member/README.md)・[既存のZIP行読取り試作](https://github.com/rvo-jp/Mizume/tree/89ffd1767f8f5650b05846b9fff6a71c2a84f90c/benchmarks/files/gtfs_zip_member)

MBTAの2025年5月21日版と2026年11月20日版で、PythonのZIP読取りと承認済みの `stops.txt` にバイト単位で一致した。Debian arm64で観測したファイル読取りは、約22 MBの入力で285,557バイト、約19 MBの入力で284,366バイト。どちらも末尾、中央ディレクトリ、選択ローカルヘッダー・名前・圧縮データの五回だった。 `zip-store` が生成したUTF-8名と空のファイル、上限、重複、索引やチェックサムの不一致、出力失敗も試した。四対象で保存例11件と独立条件24件を通した。x86_64はRosettaとQEMUを使用した。 [読取り範囲・ハッシュ](../measurements/positioned-file-input/zip-member.json)・[独立したZIP試料と採点](../../benchmarks/files/zip_member.py)

SHA-256の承認引数については、16進変換、CLI用の成否、結果の照合を別の標準モジュールにまとめ、既存の `sha256-export` と共有した。両アプリ内に置いた各198ノードの実装を共通化し、以前のSHA-256コアの固定値を維持した。v0.9.0から発行した既存の `sha256-export` SPGも、公開入口のIDを保つ一つの構造トランザクションで改訂し、承認版の11例と一つの規則を照合した。 [承認モジュール](../../stdlib/README.md#sha256_approval)

macOS arm64ではこの出力をそのまま `gtfs-stop-query` へ渡した。両年に共通するID10件、各年にだけあるIDを3件ずつ、どちらにもないID1件をPythonのCSV読取りで独立に選んだ。両版とも17件の照会で13件の停留所と4件の不在結果が一致した。 [対象アプリ](../../apps/gtfs-stop-query/README.md)・[照会結果の照合値](../measurements/positioned-file-input/zip-member.json)


### 4 GiBを超えるZIPの位置を解決する

既存の選択・展開・確定経路の前段で、ZIP64終端とロケーターを照合し、中央ディレクトリのローカル位置を64ビットで解決するようにした。位置の加算と比較には既存の `size` を使う。メンバーのZIP64追加欄で位置を指定した場合は、署名付き記述子にある二つの64ビット長まで照合する。圧縮・展開各2 MiB、中央ディレクトリ64 KiB、累積2,228,291バイトの上限を維持した。 [対応範囲と発行](../../apps/zip-member/README.md)・[PKWARE仕様](https://pkware.cachefly.net/webdocs/casestudies/APPNOTE.TXT)

Metaの公開DINOv2アーカイブは4,546,108,579バイトで、索引に569件がある。強いETagで同じ版の四範囲を取得し、元の位置に置く疎ファイルを作った。取得した範囲だけが原本と同じ。4 GiBを超える位置の `version` の2バイトと、位置ゼロのもう一つのメンバーのバイトがPythonのZIP読取りとmacOSのInfo-ZIPに一致した。二つの記述子は24バイトと16バイトで、メンバーの内容はバイトとして比較した。Debian arm64の `version` には同じ記述子から7回、計40,331バイトを読んだ。 [Metaの公開データ](https://github.com/facebookresearch/dinov2)・[元バイトの範囲、ETag、SHA-256](../measurements/positioned-file-input/zip64-member.json)

macOSとDebianのarm64で発行時の13条件、従来の独立条件24件とMBTA二版、ZIP64の独立条件11件を照合した。読み込んだ末尾の不一致、範囲外の位置、空メンバーでの記述子の末尾の不一致では既存の宛先とinodeを保った。改訂はSPGとその検査に収まった。 [独立した採点](../../benchmarks/files/zip_member.py)

再現では記録中の `ranges` ごとに `Range: bytes=開始-終了` と指定ETagで `If-Match` を送る。206の範囲・全長・ETag、各SHA-256を照合し、論理長 `logical_size` の新しいファイルへ `seek` して書く。そのファイルを独立採点の `--zip64 ファイル メンバー SHA-256` に渡す。

### 大きな表は下流の取込先で処理する

MBTA二版の `stop_times.txt` は展開すると129,803,075バイトと109,360,123バイトになる。PythonのZIP読取りから64 KiBずつDuckDB 1.4.4へ送り、停留所別の件数を保存した。下流に一ファイル64 MiBの上限を設定したmacOS・Debian arm64で、完成DBはどちらの版も536,576バイト。2,760,648件・7,731停留所と2,335,272件・7,615停留所の全出力がPythonの独立CSV集計と一致した。CRC不一致と承認SHA-256の不一致では旧DBの内容とinodeを保った。後者ではDuckDBが成功しても親が確定を拒否した。 [比較のコードと手順](https://github.com/rvo-jp/Mizume/tree/8b0bcc5e9f6450ff652b69315153e9bf29da3018/benchmarks/files/gtfs_stream_db)

生の表を保持する工程では、展開後のストリームを既存の `sha256-export` で保存できる。macOS arm64で二版とも承認バイトと一致した。一ファイル64 MiBの上限下ではv0.9.0から発行した実行ファイルが `SIGXFSZ` で終了し、旧出力は残ったが一時ファイルも残った。出力する生成実行ファイルの処理を改訂し、同じ二版で終了値74、`io_failed`、旧宛先の保持と一時ファイルの破棄を確認した。macOS・Debian arm64では、既定のシグナル処理で起動する回帰試験も通した。下流が生のファイルを要求する新たな用途が出るまで、`zip-member` の2 MiBの対応範囲を維持する。 [書込み上限と確定](../DESIGN.md#バイトバッファとファイル)・[回帰試験](../../benchmarks/files/test_output_writes.py)

## 検証した環境

macOSとDebianのarm64・x86_64で同じ32アプリを発行し、各環境で保存条件446件を通した。x86_64はRosettaを使用した。macOS arm64でRustの100件、ほかの三環境で対象を絞ったPythonの93件が通った。位置指定読み取りの四つの試験はメモリと未定義動作の検査を有効にしたランタイムでも通った。

macOS arm64のPython全557件は、初回にLZ4の候補選択だけが未判定となった。二回目は同項目を通ったが、既存の置換・証明・Cの結果記録に関わる五項目が失敗し、うち一件は実行期限を報告した。両回で失敗した項目だけを集め、更新前と更新後から別々に作った処理系で動かすと、どちらも全6件が通った。二回の全回帰の結果と別に記録し、失敗の頻度や原因は確定していない。 [処理系の版と検証結果](../measurements/positioned-file-input/results.json)
