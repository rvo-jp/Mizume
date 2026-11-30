# 二欄のCSVメタデータをCとC++で使う
<!-- authority: agent -->

`columns.component.json` は呼び出し側の物理行を読み取り専用で借りる。行の上限は1 MiB。入力行にはLFを含めず、最後のCRとヘッダーのBOMは位置を保ったまま解析する。1始まりの列を二つ指定する。範囲の終端は範囲に含まない。

現行の入口は整数の状態値を返し、成功時だけ列数と二つの開始・終端を20バイトの領域に書く。各値は32ビットのリトルエンディアン。状態値は成功0、行の形式または容量違反1、列の欠落2、出力容量不足3、ヘッダー指定の誤り4。失敗時の出力と、成功時の20バイトより後ろは保持する。ポインタと長さの組は、渡した範囲に必要な読み取り、または書き込みが可能であることをCの利用側が保証する。

実験用のもう一つの入口は、同じSPG解析から状態と各位置を返す。所有レコードから得たフィールドを名前付きC構造体に渡す短いアダプターを生成する。Cの構造体の返却方法は対象環境のClangが選ぶ。この入口の生成は研究手順の一部。

## 実行

この固定コミットの処理系をビルドし、新しい作業先を渡す。

```sh
cargo build --release --locked
sh benchmarks/files/native_csv_metadata/build_and_check.sh \
  "$PWD/target/release/mizume" "$work"
```

通常の発行経路で保存例9件を実行し、Cヘッダー、動的ライブラリ、オブジェクトを得る。C++17クライアントで両入口の範囲、引用、空値と異常入力を照合する。C17クライアントは位置情報を使って、元の行から二つの欄を直接読む。

比較には[原本の版とSHA-256](../../../docs/measurements/gtfs/owned-row-index/results.json)を照合したMBTA 2025-05-21とCTAの `stop_times.txt` を使う。Zipからの展開後のパスを指定する。

```sh
PYTHONPATH="$PWD" python3 benchmarks/files/native_csv_metadata/compare_columns.py \
  "$work" "$mbta_stop_times" "$cta_stop_times" "$results"
```

両入口で元の全行から `trip_id` と `stop_id` のバイト範囲を取り出し、PythonのCSVパーサーで値を照合する。両方の出力ハッシュを確認してから、同じ入力で予備1回と本計測7回を交互に実行する。
