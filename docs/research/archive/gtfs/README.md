# GTFS の集計と停留所名結合の Rust 対照
<!-- authority: agent -->

この資料は実験時の対照を固定する。以下の手順で既存のRust比較用クレートを取得し、この版の二つの `.rs` ファイルを追加する。

```sh
control="$(mktemp -d)"
git archive f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724 benchmarks/files/projection_rust | tar -xf - -C "$control"
rustdir="$control/benchmarks/files/projection_rust"
cp docs/research/archive/gtfs/gtfs-route-tally-rust.rs docs/research/archive/gtfs/gtfs-route-stop-names-rust.rs "$rustdir/src/bin/"
printf '\n[workspace]\n' >> "$rustdir/Cargo.toml"
cargo build --locked --release --manifest-path "$rustdir/Cargo.toml" \
  --bin gtfs-route-tally-rust --bin gtfs-route-stop-names-rust
```

[2025-05-21公開のMBTA GTFS ZIP](https://cdn.mbta.com/archive/20250521.zip) の SHA-256 は `0080c5e7b934984d11c077e80a7f9e4fd1e69fa26436de70ac9051b3897b94a8`。ZIPから `trips.txt`、`stops.txt`、`stop_times.txt` を展開し、名前付き出力を別のファイルにする。

```sh
"$rustdir/target/release/gtfs-route-tally-rust" trips.txt stop_times.txt rust-tally.csv
"$rustdir/target/release/gtfs-route-stop-names-rust" trips.txt stops.txt stop_times.txt Blue rust-names.csv
```

両対照はCSV境界とUTF-8を検査し、便と停留所の索引にはハッシュ表を使う。最後の便IDを覚えて連続する参照を共有する。名前付き出力ではメタデータを照合し、一時ファイルを同じ親ディレクトリ内で置換する。生成した表をMizumeの同じ製品のCSVとバイト単位で比較できる。

全便を選択する負荷では、元の列とすべての便を保ったまま、`trips.txt` の各行の `route_id` を `all` に置き換える。 `stops.txt` と `stop_times.txt` は原本を使う。比較表ではRust 1.96.1とApple Clang 21.0.0を使った。
