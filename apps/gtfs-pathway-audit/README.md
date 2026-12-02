# gtfs-pathway-audit
<!-- authority: agent -->

固定したMBTA GTFSの版で、指定した駅の入口・停留所間を点検する。徒歩、エレベーター、改札と出口を使い、指定した施設を経由する辺を除く。通れる場合は最少辺数の経路を元の通路IDと方向で報告する。到達不能なら、起点からたどれる停留所の全集合を報告する。駅構内の静的データと指定規則を対象とする。実際の施設稼働、通路の幅・勾配、通過可否は別途確認する。 [GTFSの通路規則](https://gtfs.org/documentation/schedule/reference/#pathwaystxt)・[MBTAの収録と施設の仕様](https://github.com/mbta/gtfs-documentation/blob/master/reference/gtfs.md#pathwaystxt)

## 発行と利用

ZIPから点検用ファイルを作る工程にはPython 3.11以降を使う。既知のSHA-256で原本全体を照合し、同じバイトから `stops.txt`、`pathways.txt`、`facilities.txt` を展開する。停留所の親をたどり、両端点が指定した駅に属する通路だけを使う。準備は新規ファイルを作り、既存ファイルの上書きを拒否する。次の例は [MBTA 2026-11-20の公開ZIP](https://cdn.mbtace.com/archive/20261120.zip) から二版の比較に使った入力を準備する。

```sh
work=$(mktemp -d)
python3 tools/build_application.py gtfs-pathway-audit --mizume "$mizume" --directory "$work/bin"
python3 apps/gtfs-pathway-audit/prepare.py "$feed" \
  10b653ec53ade63049ec8606451edc4a864c2216a8e3f76fc5c59d907909faf2 \
  place-dwnxg "$work/downtown.mzp"
"$work/bin/gtfs-pathway-audit" "$work/downtown.mzp" "$work/report.tsv" \
  325130fa1c77c799fbb434a94f85342246d81f39e864d4fa444b951c62e0b81e \
  door-dwnxg-101arch 70021 998
```

点検には、発行したネイティブ実行ファイル、承認済みの `downtown.mzp`、独立に承認したSHA-256があればよい。閉鎖を指定しない場合は末尾の引数に空文字を渡す。上記の点検では設備998を閉じた条件で、設備869と999を経由する7辺を報告する。設備869を閉じると、同じ規則では27停留所へ届き、目的の停留所は集合に含まれない。

成功時には指定した通常ファイルへUTF-8のTSVを発行する。既存の報告は成功時だけ置換する。入力と同じ実体、出力先のシンボリックリンク、ディレクトリ等は拒否する。無効なSHA-256引数または入力にないIDは64、ハッシュ違いと形式違反は65、メモリ確保の失敗は66、入出力の失敗は74。実行中は入力の名前・内容と出力の名前を安定させる。 [保存と宛先検査](../../docs/PROTOCOL.md#成功時に出力ファイルを置換する)

## 停止条件を一括で点検する

以下は開発版から発行した実行ファイルで使える。v0.13.0の添付では単独点検を使う。

`--check scenarios` では、同じ駅・起終点について最大8件を一つの承認入力から点検する。末尾の一引数にLFで区切った行を渡す。各行は二列を一つのタブで区切る。両列が空なら停止なし、第一列だけなら一設備、両列があれば二設備を閉鎖する。行末のLFは省ける。空の一覧、余分な区切り、未知の設備、同じ行で同一設備を二度指定した場合は64で拒否する。全条件を検査し、報告は一度だけ確定する。

```sh
checks=$(printf '\t\n998\t\n999\t\n998\t999')
"$work/bin/gtfs-pathway-audit" --check scenarios "$work/downtown.mzp" "$work/scenarios.tsv" \
  325130fa1c77c799fbb434a94f85342246d81f39e864d4fa444b951c62e0b81e \
  door-dwnxg-101arch 70021 "$checks"
```

グラフの読取り・承認・隣接範囲の構築は一度。各条件で探索状態を初期化する。先頭行は `audit-batch`、版 `1`、対象範囲、方針、両SHA-256、駅、起点、終点、境界で除外した件数、条件数の順。その後は入力順に `scenario`、1始まりの行番号、二つの停止設備欄、判定を一行書き、下記の `edge` または `stop` の行を続ける。オプションを省いたときは `--check single` と同じ従来の入口と出力を使う。

## 報告の項目

- 先頭行は `audit`、版 `1`、対象範囲 `station-induced`、方針 `walk-elevator-fare-gates-v1`、元ZIPのSHA-256、点検用ファイルのSHA-256、駅、起点、終点、閉鎖設備、駅境界で除外した通路の件数、判定の順。閉鎖設備の空欄は指定なしを示す。
- `reachable` では、後続の各行が `edge`、元の通路ID、移動元、移動先、設備ID、方向 `forward` または `reverse`。設備なしの場合は空欄。同じ辺数なら、起点、終点、通路ID、向きで整列した入力から幅優先探索が最初に発見した経路を使う。
- `unreachable` では、`stop` と元の停留所IDからなる行を、UTF-8のバイト順で出力する。この集合は起点を含み、指定規則で許可した辺を辿っても外に出ず、終点を含まない。

## 点検用ファイル

`MZP2` のヘッダーは92バイト。先頭の4バイトに形式識別子があり、次の6個の符号なし32ビット値に頂点数、有向辺数、施設数、通路ID数、駅境界で除外した件数、ID域のバイト長を持つ。元ZIPのSHA-256を末尾の64バイトに持つ。各有向辺は起点、終点、施設、通路種別、通路ID、向きを符号なし32ビット値で持つ。施設0は設備なしで、他の序数は施設表の1始まり。他の参照は0始まり。向きは前進0、逆1。

辺に続く32ビットの位置表は、駅、停留所、施設、通路の順で各IDの開始位置を保持し、末尾位置を一つ加える。整数はリトルエンディアン。各IDは1〜512バイトのUTF-8で、ASCII制御文字を含まない。停留所、施設、通路の各表は別々に整列し、表内のIDは一意。両方向を持つ通路は同じIDを二つの辺から参照できる。

ネイティブ入口は、同じファイルから読んだ同じバイトのSHA-256とレイアウトを検査してからIDを照合する。局所配列で各頂点の隣接範囲を組み立て、前駆の辺を保存して探索する。1駅あたり256頂点、8,192有向辺、ID域2 MiB、ファイル全体2,360,420バイトまで。準備のZIPは64 MiB、各表は2 MiBまで。元の表とID・移動種別の意味対応は、使用する投影器とその成果物の承認に依存する。

独立照合は `python3 -m benchmarks.files.gtfs_calendar.station_pathways "$bin" "$feeds"`。元CSVと点検用ファイルの全辺を照合し、実際の照会の経路・到達集合・報告、旧ファイルを保持する境界を検査する。 `--compare-with` には、同じ入力・出力契約を使う [Rust対照](https://github.com/rvo-jp/Mizume/tree/ee8d279c22bd8067131d2f69d6270161e6dd5eae/benchmarks/files/pathway_rust) のリリースビルドを指定できる。

一括点検の独立照合は `python3 -m benchmarks.files.gtfs_calendar.station_outages "$bin" "$feeds"`。計測する場合は `--measure`、同一の入力と出力を使う対照も計測するときはさらに `--compare-with` に [一括対応のRust対照](https://github.com/rvo-jp/Mizume/tree/799315f51acd531e8055ed00c1efed5c5a2bc1d9/benchmarks/files/pathway_rust) のリリースビルドを指定する。
