# ファイルを開けない外部デコーダーの試作
<!-- authority: agent -->

PMTilesのディレクトリをgzipで展開し、PNGの位置を選ぶ処理を、ホスト関数を持たないWebAssemblyモジュールに置く。ホストが通常ファイルを一度開き、アーカイブが宣言した範囲を確認してから必要なバイトをコピーする。モジュールはファイル名やホストメモリを受け取らない。ファイルから読み出す位置はホストが確認し、出力のPNGは公式ツールと照合する。この試作のホストは独立した実行ファイルで、Mizumeの構造操作や発行条件には組み込んでいない。

## ビルドと再現

ゲストはClangとLLD 19、[zlib 1.3.2](https://github.com/madler/zlib/tree/51b7f2abdade71cd9bb0e7a373ef2610ec6f9daf) で作る。既存のネイティブ試作と同じデコーダーを使用する。ホストはRust 1.89以降、[Wasmi 2.0.4](https://github.com/wasmi-labs/wasmi/releases/tag/v2.0.4) を使用する。

```sh
cargo build --locked --release --manifest-path benchmarks/files/closed_wasm_provider/Cargo.toml \
  --target-dir "$work/host"
sh benchmarks/files/closed_wasm_provider/build_guest.sh "$zlib_source" "$work/codec"
sh benchmarks/files/closed_wasm_provider/build_rejected.sh "$work/rejected"
```

[PMTilesのネイティブ試作](../pmtiles_directory/README.md#一度開いたアーカイブからpngを選ぶ) の指示で、同じ入力を選ぶネイティブ実行ファイル、アーカイブの部分再現とボストンの小片、Mizumeの `png-export`、公式の `pmtiles` を用意する。

```sh
python3 -m benchmarks.files.closed_wasm_provider.observe \
  "$work/host/release/closed-wasm-provider" "$work/codec/codec.wasm" "$work/rejected" \
  "$native_selector" "$png_export" "$pmtiles" "$sparse_pmtiles" "$boston_pmtiles"
```

比較器はルート索引とリーフ索引のある二つの実データを使う。ゲストとネイティブ版の出力を公式ツールのPNGおよび `png-export` の検査結果と照合する。索引の展開で容量の境界とCRC違反を試す。インポート、開始関数、計算量上限と出力サイズの違反、無効な転送アドレス、相対範囲の越境、宣言済み範囲の改変、FIFOを拒否し、その際は標準出力にデータを書かないことを確かめる。

ホストは入力モジュールを64 KiBまで、メモリを640 KiBに固定し、入力と出力の転送をそれぞれ128 KiBまでに制限する。各呼び出しを新しいインスタンスで実行し、スタックと燃料に上限を設ける。燃料6,000,000は1呼び出しの上限で、ヘッダー1回と索引最大4回の探索を許す。燃料はホストのファイル読取りや実時間を計らない。PNG読取りは最大2 MiBとする。ホストはアーカイブが宣言した範囲を外れる出力を拒否する。範囲内で要求したタイルを正しく選ぶことは、そのアダプターの実装と照合で確認する。隔離の保証は、ホストと実行エンジンの正しさに依存する。ホストは抽出成功後に標準出力へ選んだバイトを書く。PNG検査と名前付き宛先への発行は、このホストとは別の工程で行う。
