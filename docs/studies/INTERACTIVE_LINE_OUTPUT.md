# 入力を開いたまま完全な応答を返す
<!-- authority: agent -->

ファイルの一括処理は、EOFまで入力を検査してから出力すると、後半の違反で前半の出力が漏れるのを防げる。クライアントが一件を送り、応答を読んでから次を送る場合、同じ方式は応答を保留する。既存の停留所名付きCSVでは、有効な入力を送り、標準入力を200ミリ秒開いたままにしても受け取るバイトはなく、閉じた後で全結果を受け取った。

`gtfs-stop-query` は、停留所名の索引を作ってから一件ずつ応答する。行を出力する畳み込みに、LF込みの応答上限を追加した。応答全体を固定上限の領域に組み立て、LFと容量を検査してから送る。行の途中や容量超過では当該応答を送らず、すでに受け取った応答を保つ。一括処理では従来の確定条件を使う。 [CLIと応答の形式](../../apps/gtfs-stop-query/README.md)・[構造操作と上限](../PROTOCOL.md#受け取った行ごとに標準出力へ応答する)

機構の試験では、要求を二回に分けて送り、改行を送る前の応答が空であることを確かめる。改行後は標準入力を閉じずに読み取り、さらに別の要求を送る。容量超過、応答の途中のLF、終端のない入力では、すでに受理した応答だけを保持する。標準入力が双方向ソケットで標準出力が閉じていた場合に、複製した入力のFDに書き込まないことも確認した。 [実際に開いた通信路を使う試験](../../benchmarks/file_folds/test_stdout_frames.py)

## 実フィードを独立したクライアントから照会する

CTAの固定フィードに含まれる11,107件から、停留所IDを整列して47件おきに選び、未登録と形式違反を加えた。Python標準CSVの独立したパーサーで各応答を照合した。一回のセッションは239件。最初の応答の後、作業用にコピーした名前表を削除しても、そのセッションで残りの照会を完了した。初期化時の読み取りから、後続の応答に必要な値を所有できている。

同じPythonクライアントと入力で、Rustのバッファ付き標準入出力とハッシュマップを使う対照を比較した。Apple M1、準備1回、本計測7回、実行順を交替した。下表は初回応答とセッション全体の経過時間、および各回の初回を除く応答時間中央値の中央値。初回応答には索引の構築が含まれる。 [固定ソースと再現用クライアント](https://github.com/rvo-jp/Mizume/tree/992b173ae646a87c17f66b8f1c50fbc9488639a8/benchmarks/files/line_replies)・[計測記録](../measurements/gtfs/interactive-line-output/results.json)

| 方式 | 初回応答 | 2件目以降 | 239件のセッション |
| --- | ---: | ---: | ---: |
| Mizume | 5.59 ms | 7.67 µs | 10.33 ms |
| Rust | 4.13 ms | 7.90 µs | 8.75 ms |

初回応答はRustが約1.46 ms短かった。索引構築後の応答は両方式で約8 µsだった。標準入出力で対話する用途の比較で、別のデータや通信路では読み取り、起動、同期にかかる時間が変わる。

停留所名の結合と対話用のアプリは、キー、元の欄、改行を正規化した行を同じ入力から借りる標準モジュールを共有した。二つのコンポーネントで234ノードを除き、共通モジュールに131ノードを追加した。既存の9モジュールの固定ハッシュと、両アプリの入口・保存条件のIDを保った。ヘッダーの先頭の欄を選ぶ場合は、キー側と同じBOMの扱いを独立した発行条件で確認した。 [標準モジュール](../../stdlib/README.md#physical_csv)

macOS arm64、macOS x86_64（Rosetta）、Debian 13 arm64で、31アプリの保存条件437件を環境ごとに検証して発行した。macOS arm64の全回帰はRust 99件とPython 553件。残る二環境では、入出力、索引、射影、ファイル効果などの関連試験87件ずつを実行した。 [検証したコミットと成果物のハッシュ](../measurements/gtfs/interactive-line-output/results.json)

## 公開ソースから稼働中のカタログを切り替える

新しいDebian GNU/Linux arm64のチェックアウトで、公開コミット `60723f95` をRust 1.89.0とClang 19.1.7でビルドした。アプリの手順を使い、標準モジュールと構造コンポーネントをコピーして `gtfs-stop-query` を発行した。発行前の保存条件5件が通った。 [利用とビルド](../../apps/gtfs-stop-query/README.md)・[処理系と成果物のハッシュ](../measurements/gtfs/interactive-line-output/catalog-rollover.json)

MBTAの2025年5月21日と2026年11月20日の公開アーカイブを取得し、SHA-256を確認した。Python標準のCSVパーサーで両方の名前表の期待値を作った。共通IDの454件で名前が変わり、207件のIDが削除され、216件が加わった。両版の和集合に未登録のIDを一件加えた10,540件を、新候補の事前確認、切替後の旧セッション、切替後に開始した新セッションのそれぞれで照合した。各問い合わせへの応答は、標準入力を開いたまま確認した。 [MBTAの公開アーカイブ](https://github.com/mbta/gtfs-documentation/blob/master/reference/gtfs-archive.md)・[実データの照合記録](../measurements/gtfs/interactive-line-output/catalog-rollover.json)

利用側が検査済みの候補を元と同じパスへ置き換えた。稼働中の旧セッションは索引を作ったときの値を返し、新しく開始したセッションは更新後の値を返した。重複IDを含む別候補は終了値65で拒否され、標準出力はなかった。利用側はこの候補を置き換えに使わず、稼働中のファイルのハッシュと旧セッションの応答を確認した。置き換え自体は利用側が行う。第三者による導入時間、継続運用、複数の改訂にかかる費用はこの試験の対象外。 [独立したクライアントのソース](https://github.com/rvo-jp/Mizume/blob/c6aef9bb05a951250774e348e97fba210e3d96ab/benchmarks/files/gtfs_calendar/catalog_rollover.py)

取得した二つのアーカイブと発行済みのアプリの絶対パスを渡す。各入力のSHA-256は照合記録を使う。

```sh
git worktree add --detach "$client_source" c6aef9bb05a951250774e348e97fba210e3d96ab
(
  cd "$client_source"
  python3 -m benchmarks.files.gtfs_calendar.catalog_rollover "$query_binary" \
    --before "$mbta_20250521" "$mbta_20250521_sha256" \
    --after "$mbta_20261120" "$mbta_20261120_sha256"
)
```

## 二つの接続で一つのカタログを照会する

既存の機能だけで、固定したMBTAカタログを二つのローカル接続から照会した。同じPythonのUnixソケット仲介で、v0.5.0の `gtfs-stop-query` 一プロセスを共有する場合と、Mizumeで発行したCライブラリを介して検査済みの画像一つを共有する場合を試した。macOS arm64とDebian arm64で、全10,332件の名前を独立CSV読取りの結果と照合した。Aが要求の改行を送る前と、Aの応答書込みが同じ箇所で止まっている間にBが応答を得た。半閉塞、切断、上限超過、CRLFと不正なCRも確認した。子プロセスとの交換が期限切れの場合はその子を廃棄し、待っていた別の要求へ遅延応答を渡さない。 [実装・再現手順](https://github.com/rvo-jp/Mizume/tree/42d7eb0dc0d611be2398a43468bc87d1c991e19e/benchmarks/files/live_stop_sockets)

単体のCLIは累積上限で終了値65を返し、16,368件まで応答した。固定入力を共有する仲介で子を一度更新すると16,384件すべてに応答した。単一画像とC ABIでも、画像を一度検査して全件に応答できた。この用途でソケットの新しい言語操作は追加しない。任意の外部接続を扱う同時処理、認証、ライブ更新、運用負荷下の応答時間は別の要件になる。 [環境別の照合結果](../measurements/gtfs/interactive-line-output/socket-broker.json)

## 読取り接続を維持して同じSQLite DBを更新する

同じデータベースを開き続ける利用側のために、SQLite 3.54.1のWALと既存のC資源スコープで停留所カタログの更新を試した。Mizumeは承認済みSHA-256に一致する正規化文書だけを受け入れ、書込み権を得た後に現行版を照合する。停留所の行と版の由来を書き、確定前に件数と由来を読み直して、一つのCOMMITで公開する。C側はSQLiteの接続・文・引数束縛を扱い、未確定の終了時にロールバックする。 [実装・再現手順](https://github.com/rvo-jp/Mizume/tree/010edddc4ed7f99e5ed55d2fbc9ed18985d76d05/benchmarks/files/sqlite_live_catalog)・[SQLiteの分離](https://sqlite.org/isolation.html)

macOS arm64とDebian arm64で、MBTA二版の全10,323件と10,332件を独立したSQLite接続から照合した。同じファイルを使い、確定前に開始した読取りは旧版を、確定後の接続は追加216件・削除207件・改名454件を含む新版を返した。競合、古い版を前提にした更新、途中の重複、確定時の外部キー違反など12項目を確認した。試験用の書込み手順をWALへ420,272バイトが出た確定直前に強制終了し、旧版の全行と由来を読み出して再試行できた。 [入力・発行・検査記録](../measurements/gtfs/live-sqlite-catalog/results.json)

同じDBを外部利用者が開き続ける案件が生じた時に、カタログファイルの世代切替と比較して採否を決める。既知のUTF-8スキーマに限る試作で、任意の既存DBへの移行や電源断時の耐久性は評価していない。COMMIT後に完了応答を受け取れなかった場合は、DBの版を読み直して結果を確認する。

### 確定済み要求の応答を取り戻す

従来版の標準出力を受けるパイプを閉じてからMBTAの更新を実行すると、DBは新版に確定していたが、呼出し元は成功応答を受け取れなかった。同じ要求を再送しても、旧SHA-256が現行と合わず、`stale_catalog_revision` を返した。その後に別の更新が進む場合、現行の内容から最初の要求の結果は特定できない。 [従来版と対照の結果](../measurements/gtfs/live-sqlite-catalog/receipt-replay.json)

別の管理テーブルに要求IDと旧・新SHA-256を保存し、停留所と受領記録を同じSQLiteトランザクションで確定した。macOS・GNU/Linux arm64で、10,323件と10,332件を独立した読み取り接続から照合した。確定後に標準出力を失い、別IDで元の内容へ戻した後でも、最初の要求は論理状態を変更せず `applied` を返した。同じIDで旧・新SHAの片方を変えるとそれぞれ拒否した。受領行の挿入が無視された場合と、確定前に強制終了した場合は、カタログと受領記録の両方を保持できた。

再送では元の承認済み文書を読み直し、書込みロックの競合は起こり得る。旧SHAは内容の一致を表し、同じ内容が再び現行になったときに新IDでの更新を許す。通常のSQLiteでも同じ保証を再現した。アプリの規則と順序がSPGで表現できることを確認し、試作を公開研究枝に置いた。 [取得と再現方法](https://github.com/rvo-jp/Mizume/tree/e95050f8754877ecec1aadf9792f6a41cc9995c8/benchmarks/files/sqlite_live_catalog)

## 承認済みZIPから表を一件だけ確定する

MBTAの配布ZIPから `stops.txt` を一件だけ選び、`gtfs-stop-query` が索引を作れることを確かめてから宛先を置き換える手順を追加した。原本は通常ファイルとして一度だけ開き、取得した全バイトを私有スナップショットに収めながら承認済みSHA-256に照合する。原本取得の上限は開始時のファイル長と実読取りの両方に適用する。ZIPの索引と項目名の照合にはCPythonの `ZipFile` を使う。ASCIIの固定名 `stops.txt` が一件だけ必要で、処理するのはStoredとDeflateのZIP32ローカル項目。 [処理コード](../../benchmarks/files/gtfs_calendar/prepare_stop_catalog.py)

展開は大きさを制限して行い、ローカルと中央のヘッダー、全展開バイトの長さとCRC-32、Deflateの終端と圧縮範囲の消費を照合する。初期実装で使った `ZipExtFile` は宣言長で出力を切り詰める。宣言長とCRCが正しい接頭辞だけを示す対照を加え、余分な展開データを拒否するようにした。候補は閉じてから信頼した発行済みのチェッカーに渡し、その成功後に同じファイルシステム上で置き換える。索引のメモリ、同時更新の世代順、電源断からの復旧はこの手順で測っていない。 [異常系の検査](../../benchmarks/files/test_gtfs_ingest_handoff.py)

固定したMBTA二版で、取得と展開の上限を実際の長さと同じ値にして成功を確認した。新版の展開上限を1バイト下げると旧宛先が残った。正常な置換では、開いたままの旧セッションと置換後に開いた新セッションのそれぞれで10,540件が、独立CSVパーサーの結果と一致した。macOSとDebianのarm64、CPython 3.13.5で同じ結果を得た。圧縮側で読み取った原本は22,004,282バイトと19,260,088バイト、選んだ表は1,585,612バイトと1,585,856バイトだった。 [処理系、原本、発行したチェッカーと結果](../measurements/gtfs/interactive-line-output/bounded-archive-publication.json)

公開アーカイブのSHA-256を承認条件にする工程では、選んだ範囲だけを読んでも原本全体を照合できない。既存のZIP索引とzlibを使い、表の確認をMizumeへ渡す。読み取り場所を独自に解析する方式は、別の証拠で原本を固定でき、部分読取りが必要な工程で評価する。 [部分読取りとスナップショット](POSITIONED_FILE_INPUT.md)・[二つのZIPを直接比較した試験](https://github.com/rvo-jp/Mizume/blob/0512d2337a2a53fa8a9a1590c492655a9b6ac90f/docs/studies/GTFS_ARCHIVE_INPUTS.md)

リポジトリのルートで、[アプリの手順](../../apps/gtfs-stop-query/README.md)どおりに発行したチェッカーと、承認されたアーカイブのSHA-256、上限を渡す。終了値0では置換した表のSHA-256とバイト数が返る。

```sh
python3 -m benchmarks.files.gtfs_calendar.prepare_stop_catalog \
  "$archive" "$approved_sha256" "$query_binary" "$catalog_path" \
  --archive-limit "$archive_limit_bytes" --member-limit "$table_limit_bytes" \
  --checker-sha256 "$approved_checker_sha256"
```

固定二版で動作中の利用側を再現するには、[観測プログラム](https://github.com/rvo-jp/Mizume/blob/0ea57087745e28f4db14fda77fc430b0321400b7/benchmarks/files/gtfs_calendar/catalog_archive_rollover.py) の版を別の作業木に取得する。その作業木のルートで次を実行する。`$publisher_source` は本手順を含むチェックアウトの絶対パス。

```sh
python3 -m benchmarks.files.gtfs_calendar.catalog_archive_rollover \
  "$publisher_source" "$query_binary" "$mbta_20250521" "$mbta_20261120" \
  --checker-sha256 "$approved_checker_sha256"
```

### 承認した検査器で確認した表を確定する

検査器は実行できる通常ファイルを一度開き、開いた時点の大きさを上限として、実行可能な私有一時領域へコピーする。`--checker-sha256` に発行応答の `artifact.sha256` を渡した場合は、そのコピーを承認版と照合してから起動する。検査後の候補が通常ファイルで、展開時と同じSHA-256の場合に置き換える。成功応答に原本・検査器・確定した表のSHA-256と、検査器を承認値に照合したかを記録する。

macOSとDebianで発行した実行ファイルのハッシュを渡し、公開アーカイブ二版の切替で各環境21,080件を照合した。異なる検査器のハッシュ、通常ファイルでない検査器、候補を書き換えて終了値0を返す検査器を試し、いずれも旧ファイルを保持した。対象はMizumeから通常発行される、別の場所からも起動できる `gtfs-stop-query`。 [承認付き発行の観測](../measurements/gtfs/interactive-line-output/bounded-archive-publication.json)・[独立クライアント](https://github.com/rvo-jp/Mizume/blob/0ea57087745e28f4db14fda77fc430b0321400b7/benchmarks/files/gtfs_calendar/catalog_archive_rollover.py)

## 承認済みの表を部分読取りで取得する

運用者が配布元・版・メンバー名に対応する展開済みSHA-256を別経路で承認している場合を試した。承認済みなのは `stops.txt` の展開後の内容。別の版が同じ内容を持つ場合も、その表を取り込める。ZIP全体、他のメンバー、配布元が表示する版の確認には、原本SHA-256を使う。 [承認範囲と再現コード](https://github.com/rvo-jp/Mizume/tree/8588b8db78af3d962d705cf0450db6a551a0b539/benchmarks/files/gtfs_calendar)

ローカルではバッファなしで通常ファイルを一度開き、索引と選択項目を同じ記述子から読んだ。累積上限を実際に必要な長さから1バイト下げた場合は超過を検出して旧宛先を保持した。同じ二版とチェッカーを使い、原本全体を読むときと同じ表のハッシュに一致した。別の版の正しい表を、期待した表のSHA-256とは異なるため拒否した。未選択の項目だけを追加した対照では、表が同じため部分読取りで受理し、原本全体の照合では拒否した。 [両環境の結果とLinuxでのシステムコール](../measurements/gtfs/interactive-line-output/approved-member-ranges.json)

公式CDNからも取得した。一版につき末尾と選択項目を含む二範囲を受け取り、HTTP 206、範囲、全体長、本文長、二範囲で共通の固定ETagを確認した。リダイレクトや指示した範囲と異なる応答を拒否し、全体取得への切替は行わない。合計本文の上限は版ごとに1 MiB。ヘッダーやTLSなどの通信量は下表に含めない。二環境で展開後のSHA-256とMizumeのチェッカーの結果を合わせた。 [MBTAの版一覧](https://cdn.mbta.com/archive/archived_feeds.txt)・[HTTP検証と観測値](../measurements/gtfs/interactive-line-output/approved-member-ranges.json)

| MBTAの版 | 全体のバイト数 | ローカルの読取り量 | HTTPSの成功本文 |
| --- | ---: | ---: | ---: |
| 2025-05-21 | 22,004,282 | 285,607（1.30%） | 413,869（1.88%） |
| 2026-11-20 | 19,260,088 | 284,416（1.48%） | 412,678（2.14%） |

取得後の展開・CRC・表の検証と置換は全体取得時と同じコードを使う。アーカイブ全体を必要とせず、表だけの検査証拠を運用側が別途持つ工程に適用できる。配布元の契約や運用者の承認対象に応じて二方式を選ぶ。標準の取込手順は原本全体の承認を使う。部分読取りを試す場合は、[固定した公開研究コミット](https://github.com/rvo-jp/Mizume/tree/3dda0c89d7746b00ef934d88de30723eaaee6ed6/benchmarks/files/gtfs_calendar)をチェックアウトし、そのルートで次を実行する。パス引数には発行済み検査器と各配布ZIPの絶対パスを渡す。

```sh
python3 -m benchmarks.files.gtfs_calendar.catalog_member_pin \
  "$query_binary" "$mbta_20250521" "$mbta_20261120"
python3 -m benchmarks.files.gtfs_calendar.catalog_member_http "$query_binary"
```

## 二つの配布ZIPから表を直接比較する試作

MBTAの2025年5月21日・22日の配布物を一度ずつ開き、各 `stop_times.txt` を展開用ファイルなしで比較した。通常の発行でデコーダーのABIと承認済みハッシュを固定し、23条件を照合した。比較の6例は入力形式をZIPへ改訂し、期待する集計と各条件のIDを引き継いだ。公開ZIP自体のSHA-256は再生側で照合した。 [試作と再現手順](https://github.com/rvo-jp/Mizume/tree/89ffd1767f8f5650b05846b9fff6a71c2a84f90c/benchmarks/files/gtfs_zip_member)

展開後の二表は129,803,075バイトと129,985,578バイト。作成ファイルごとの上限を64 MiBにした実行でも、独立したCSV照合と同じ2,760,170件の一致を得た。圧縮されたファイルの長さ、圧縮側の実読取り、展開量は別々に制限した。早期に行処理を終了する場合もZIPを検証済みの終端まで確認する。片側のCRC不一致で以前の出力が残り、単独で収まるZIPと通常ファイルを一緒に読むと共通の累計上限で拒否した。 [観測と異常系](../measurements/gtfs/interactive-line-output/direct-archives-research.json)

macOS arm64の7回のCPU中央値はMizume 1.377秒、Rust対照1.131秒。対照で測った範囲は同じ集計結果と個別ファイルの上限。Mizume試作は圧縮側の累計とDEFLATEの終端も検査する。導入は研究枝に保留する。採用を判断するには、デコーダーの対応範囲と維持費と、もう一つの実案件で必要となる入出力とを確かめる。 [実行条件と対照](../measurements/gtfs/interactive-line-output/direct-archives-research.json)
