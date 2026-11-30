# 整列した射影によるGTFS横断照合の対照
<!-- authority: agent -->

既存の行併合で同じ集計を行うための研究用資産です。正規化、便の並べ替え、停車時刻の必要時の整列、併合のCPU時間と一時ファイル量を含めます。対照は正しい入力が与えられた場合の件数を照合します。異常時の順序と診断は直接版の保持条件で検証します。

## データ

mainの研究記録にある版とSHA-256を照合し、専用作業ディレクトリの `mbta_20250521/` と `cta/` に `trips.txt` と `stop_times.txt` を展開します。研究結果JSONの `feeds` を `inventory.json` に抽出します。原本は収録しません。

## ビルドと計測

`project-inputs.diff` をこの枝の独立した作業ツリーで `git apply --unidiff-zero` に渡しし、その `benchmarks/files/projection_rust/Cargo.toml` から `cargo build --release --locked --bin gtfs-route-count-rust` で射影器を作ります。差分適用前の同じ対照を別のターゲットディレクトリでビルドすると、直接比較用のRustハッシュ版になります。

Mizumeの `b22136a9` をビルドし、作業ディレクトリにコピーした `route.component.json` を発行します。既存の `fold_line_pair` で左の便キーと選択フラグ、右の停車時刻の便キーを比較します。発行時に4つの保存条件を検査します。

```sh
"$old_mizume" call paired.spg.json deliver \
  '{"revision":0,"edits":[{"op":"assemble_component","component":"route.component.json"}],"output":"paired-route-count"}'
```

mainの研究記録にある直接版 `gtfs-route-count` を発行し、この対照ブランチのルートから次を実行します。引数はすべて絶対パスです。計測器は停止時刻側のキー順を照合し、順不同の場合だけ `LC_ALL=C sort -S 64M` に渡します。

```sh
python3 -m benchmarks.files.owned_index_control.compare_stage \
  "$work" "$work/inventory.json" "$normalizer" "$merge" "$native" "$rust_hash" "$work/results.json"
```
