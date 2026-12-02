# gtfs-pathway-audit
<!-- authority: agent -->

固定したMBTA GTFSの版について、指定した駅の入口・停留所間を、施設を一つ閉じた条件で点検する。徒歩、エレベーター、改札と出口の辺を使い、階段、動く歩道、エスカレーターは除く。成功した探索は最少辺数の経路を返す。経路がない場合は、起点から辿れる停留所の集合を返す。対象が収録されていない場合は入力の診断を返す。対象範囲は承認した静的データと規則で、実際の設備の稼働時刻、幅や勾配、通過可否は別途確認する。 [GTFSの通路規則](https://gtfs.org/documentation/schedule/reference/#pathwaystxt)・[MBTAの収録と施設の仕様](https://github.com/mbta/gtfs-documentation/blob/master/reference/gtfs.md#pathwaystxt)

## 発行と照会

Python 3.11以降で承認済みZIPから `graph.bin` と `labels.json` を準備する。準備に使う三表は `stops.txt`、`pathways.txt`、`facilities.txt`。同じZIPバイトからSHA-256と表を読む。停留所の親を辿り、始終点が指定した駅に属する辺だけを抽出する。駅境界を越える通路の行数は報告に残す。元の辺IDと向きを保持し、双方向の施設は両方向を閉じる。 [MBTA 2025-05-21の配布ZIP](https://cdn.mbtace.com/archive/20250521.zip)

```sh
work=$(mktemp -d)
python3 tools/build_application.py gtfs-pathway-audit --mizume "$mizume" --directory "$work/bin"
python3 apps/gtfs-pathway-audit/prepare.py prepare "$feed" \
  0080c5e7b934984d11c077e80a7f9e4fd1e69fa26436de70ac9051b3897b94a8 \
  place-dwnxg "$work/downtown"
python3 apps/gtfs-pathway-audit/prepare.py query "$work/bin/gtfs-pathway-audit" "$work/downtown" \
  a095df14f073b179d670fc17d3f58ed3efbbeea11e0ef187538889fc515989b5 \
  door-dwnxg-101arch 70021 --closed 998
```

照会は独立に承認したグラフのSHA-256を指定する。グラフに保存したSHA-256でラベルを照合し、ネイティブの報告をGTFS IDに戻す。名前付きの序数報告はネイティブ入口が成功したときだけ置き換わる。IDによるJSON報告は標準出力へ返す。実行には、このコンポーネントから発行した信頼済みの実行ファイルを使う。

## 入力と近道の定義

グラフは `MZPA` の版識別を持つ固定幅の有向辺表。48バイトの先頭に頂点数、辺数、施設数とラベルの32バイトSHA-256がある。各辺は起点・終点・施設の序数と通路種別を4バイトずつリトルエンディアンで保持する。準備側は辺を起点、終点、`pathway_id`、向きの順に整列する。序数は一つの承認済みグラフ内で使う。施設序数0は施設に関連付かない辺または閉鎖指定なしを示す。

ネイティブは、上限を検査して読み込んだ同じバイトをSHA-256で照合し、始終点・種別・施設の範囲と、起点での整列を検査する。検査しながら、各頂点の辺が始まる位置を作る。固定容量のキューと到来辺を使う幅優先探索は、同長なら最初に発見した経路を報告する。到達不能なら、許された辺を辿っても外へ出ない到達集合を報告する。1駅あたり256頂点、8,192有向辺、グラフ131,120バイトまで。準備のZIPは64 MiB、各表とラベルは2 MiBまで。

直接実行する場合は `gtfs-pathway-audit GRAPH OUTPUT EXPECTED_SHA256 FIRST LAST CLOSED_FACILITY` と指定する。成功時の報告は `reachable` と続く経路の辺序数、または `unreachable` と続く停留所の序数を各一行に書く。入力と同じ実体の宛先や、通常ファイル以外の既存宛先は拒否する。実行中はパスと入力内容を安定させる。 [出力の確定と宛先の検査](../../docs/PROTOCOL.md#成功時に出力ファイルを置換する)

独立した照合は `python3 -m benchmarks.files.gtfs_calendar.station_pathways "$bin" "$feeds"` で実行する。二版の元CSVから辺を作り、最短性、報告した辺、到達集合、版違いと境界を確認する。 `--compare-with` には [Rust対照](../../benchmarks/files/pathway_rust/Cargo.toml) のリリースビルドを指定できる。
