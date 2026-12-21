# 発行する候補の独立検査

この比較のMizume実装は `934e48c7`。実験のローカル出力は一時ディレクトリへ作る。WAVE の計測は macOS arm64 で行った。

| 入力 | SHA-256 |
| --- | --- |
| [NASA録音](https://assets.science.nasa.gov/content/dam/science/psd/mars/downloadable_items/4/5/45856_FILTERED_HIGHLIGHTS_-_Sol16RoverDriveHighlights.wav) | `7a6642b722a031dbf5e273740dca081dea0ff2727d911c291472f28bb522400c` |
| [MBTA GTFS](https://cdn.mbta.com/archive/20250521.zip) | `0080c5e7b934984d11c077e80a7f9e4fd1e69fa26436de70ac9051b3897b94a8` |

実験コードを `study`、対象の Mizume チェックアウトを `repo` とする。次のコマンドは対象リポジトリのルートで実行する。

```sh
work=$(mktemp -d)
cargo build --release --locked -p mizume
cargo build --release --locked --manifest-path "$study/Cargo.toml"
cargo xtask app build wav-wrap "$work/writer"
cargo xtask app build wav-wrap-checked "$work/checked"
cargo xtask app build gtfs-route-tally "$work/tally"
python3 "$study/reproduce.py" wave "$recording" "$work/writer/wav-wrap" \
  "$work/checked/wav-wrap-checked" "$study/target/release/verified-wave-control"
python3 "$study/reproduce.py" transit "$feed" "$repo" \
  "$repo/target/release/mizume" "$work/tally/gtfs-route-tally"
```

WAVEではPCMを別々の入力と照合先に保存する。録音一回分と四回分を使用し、出力を独立したWAVE書式と照合する。三方式の実行順を循環させ、最初の二巡を捨てる。GTFSでは停車時刻から便ごとの件数を数え、CSVを独立に作成する。一便の路線を変更し、参照が旧版のときに発行を保留すること、次版に替えると新しい集計を発行すること、最終LFの欠落を拒否することを確認する。
