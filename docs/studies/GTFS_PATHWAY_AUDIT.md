# 設備の停止を指定して駅構内を点検する
<!-- authority: agent -->

Research B の対象を、承認した入力から有向グラフを探索し、判定の根拠を発行するCLIへ広げる。固定したMBTAの版から `stops.txt`、`pathways.txt`、`facilities.txt` を読む。徒歩・エレベーター・改札と出口の辺を使い、同じ駅に属する端点だけを結ぶ。駅境界で除外した件数と適用規則を報告する。利用条件は指定した静的データに対する運用点検。 [GTFSの規則](https://gtfs.org/documentation/schedule/reference/#pathwaystxt)・[MBTAの通路と施設の仕様](https://github.com/mbta/gtfs-documentation/blob/master/reference/gtfs.md#pathwaystxt)

## 承認した辺表を使う

試作は整列済みの固定幅有向辺表を受け、全体のSHA-256、頂点・辺・施設の範囲、起点の整列を検査する。局所配列で隣接範囲を作り、前駆に頂点ではなく到来辺を保持する。平行辺から選んだ実際の通路を復元できる。到達不能では起点を含み、終点を含まず、許可辺を辿っても外へ出ない停留所の集合を返す。承認済みの入力は1駅256頂点、8,192有向辺まで。現行の局所配列と借用ビューで発行した。 [試作と再現手順](https://github.com/rvo-jp/Mizume/tree/5526a91fa6a19d3598e0be9249965d6cdb87c0b9/apps/gtfs-pathway-audit)

| 入力 | 探索の観測 |
| --- | --- |
| Downtown Crossing、通常 | 両版で7辺。設備869、998を経由 |
| Downtown Crossing、998停止 | 両版で7辺。998が999に変わる |
| Downtown Crossing、869停止 | 両版で到達不能。起点から届く停留所は27 |
| South Station、通常 | 2025-05-21は8辺、2026-11-20は9辺。最初に経由する設備が949から6476に変わる |

両arm64で12の実データ照会を、元のCSVから別に作ったグラフの最短距離と照合した。Downtown CrossingはPark Streetへの通路2行を駅境界で除外した。両版の向きを逆にした照会、別版のグラフ、水増ししたバイト、無効な辺、名前付き出力が入力の別名である場合も照合した。保持する発行条件7件、独立のネイティブ境界11件と準備・照会の境界5件を確認した。 [二版の入力と各結果](../measurements/gtfs-pathways/ordinal-audit.json)

## 同じ入力・出力での対照

同じ辺表・承認SHA・序数引数を使うRust CLIを用意し、報告が同一であることを照合した。両方の実行ファイルがarm64のSHA-256命令を含むことを確認した。四入力で各41対を交互に実行し、起動、ファイルの読取り、SHA、探索と既存の報告の置換までを測った。対ごとのMizume/Rustの経過時間比の中央値はmacOSで0.94〜0.95、Debianの仮想マシンで0.77〜0.81。データの準備、PythonによるGTFS IDの復元、実装の費用は計測外。この値は固定した二つのネイティブCLIの比較に使う。 [各環境・入力・SHA-256と測定](../measurements/gtfs-pathways/ordinal-audit.json)・[Rust対照](https://github.com/rvo-jp/Mizume/tree/5526a91fa6a19d3598e0be9249965d6cdb87c0b9/benchmarks/files/pathway_rust)

試作の利用側は照会時にグラフとラベルを読み、照合したグラフを私有の一時領域へ渡す。次は版とIDを持つ一つの承認済み入力を用意し、元のIDを指定した照会と名前付き報告を単体ネイティブCLIで行えるかを調べる。照会で必要とするプロセスとファイル、許容する入力および旧宛先の保持、同じ実データに対する報告を比較する。

## 一つの承認入力を単体で照会する

実装を、元ZIPのSHA-256、辺、ID表を持つ一つの入力に変更した。ネイティブ入口が承認値を検査し、同じ入力を借りて元のGTFS IDを照合する。元ZIPと点検用ファイルのSHA-256をTSVに残し、名前付きの報告を成功時にだけ確定する。ZIPから入力を作る工程はPythonを使い、日常の照会は実行ファイル一つで完結する。 [アプリの利用条件](../../apps/gtfs-pathway-audit/README.md)

両arm64で元CSV二版にある二駅の2,903有向辺を、投影したファイルから別に復号して照合した。通常・迂回・不能・逆方向を含む12照会の経路または到達集合が一致した。発行条件8件、独立のネイティブ境界24件、準備条件5件を確認した。旧形式、範囲外の位置、不正UTF-8、別版、多いラベル、書込みの失敗と旧宛先を照合した。二方向で同じIDを共有することで、404バイトのIDを持つ合成4,096通路を8,192辺として準備し、逆方向の経路も発行できた。 [全件照合と境界試験](../measurements/gtfs-pathways/native-audit.json)

2026-11-20版の二駅で、照会の入力は52,331→16,396バイトと162,191→48,797バイト。準備を除き、旧版でPythonが序数の実行ファイルを呼んでJSONを返す工程から、元ID付きTSVを保存する単体CLIに置き換えた。同じ経路を返すことを確認した25対の経過時間比は、旧工程を1とするとmacOSで0.058〜0.060、Debianの仮想マシンで0.015〜0.019。起動するプロセスと入力を減らした効果を含む。 [測定手順](https://github.com/rvo-jp/Mizume/blob/ee8d279c22bd8067131d2f69d6270161e6dd5eae/benchmarks/files/gtfs_calendar/station_pathway_handoff.py)

同じ入力と名前付きTSVの出力を実装したRust対照に対して、Mizumeの経過時間比は各41対でmacOS 0.93〜0.95、Debianの仮想マシン0.76〜0.90。起動、読み込み、承認、探索と保存を含む。RustもSHA-256命令を使う構成で実行した。利用手順の簡略化と、この固定された実装の経過時間を別々に評価する。 [実装と対照](https://github.com/rvo-jp/Mizume/tree/ee8d279c22bd8067131d2f69d6270161e6dd5eae)・[測定値](../measurements/gtfs-pathways/native-audit.json)
