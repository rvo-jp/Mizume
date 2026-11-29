# JSON Lines の行借用と範囲走査

`jsonl-check` は読み取り窓から各行を借り、文字コードと文法を検査する。窓内の行はコピーせず、窓をまたぐ行だけを一時領域へ集める。入れ子の状態は64要素の局所配列に保存する。各行を借りる表現を選んだことで、JSON の検査を通常の関数として再利用できた。読み取り状態として同じパーサを直接ファイルにかける構成なら、窓をまたぐ行の一時領域と一部の読み直しを省ける可能性がある。長さの検査、診断の優先順位、入れ子の状態と EOF の扱いを同じにした比較が必要になる。 [借用と容量](../DESIGN.md#一行ずつ借りる読み取り)・[CLI の契約](../../apps/jsonl-check/README.md)

## バイトごとの検査を減らす

バイトごとの構造から作った最初の実行ファイルは、長い文字列で状態が変わらない間も遷移表を読み、さらに UTF-8 の検査で同じ範囲を訪れていた。先に `view_find` で最初の非ASCIIバイトを調べると、文字コードの遷移をそこから始められる。構文側は文字列中の制御文字、引用符、バックスラッシュを `view_find` で探し、それ以前の範囲を飛ばす。エスケープ処理と文法の結果は同じ遷移表のまま。コンパイラがベクトル操作と末尾の範囲検査を生成する。 [範囲と反復の意味](../DESIGN.md#回数を範囲で指定する反復)

macOS arm64、約64 MiBずつ、CPU時間の中央値（ms）。Rust は128 KiBの `BufReader` と `memchr` で行を借り、`str::from_utf8` と `serde_json::from_str::<IgnoredAny>` で文法を検査する。両方が値の木を構築せず、各試行で終了値と標準出力・標準エラーを照合した。各列は実行順を入れ替えて7回測定し、最初の1回を別に実行した。Clang 21.0.0、rustc 1.96.1、serde_json 1.0.154を使用した。 [全試行・CPU時間・経過時間・常駐量](../measurements/jsonl-check/bounded-scan/results.json)・[対照実装](../../benchmarks/files/jsonl_rust/src/main.rs)

| 入力 | Rust | 逐次遷移 | ASCII の接頭部を先読み | 文字列の区間も飛ばす |
| --- | ---: | ---: | ---: | ---: |
| 短い ASCII の行 | 89.57 | 449.73 | 221.90 | 118.53 |
| 多言語を含む短い行 | 94.27 | 460.07 | 328.78 | 211.07 |
| 長い ASCII の文字列 | 16.82 | 500.97 | 225.01 | 13.14 |

採用した区間走査は、長い文字列で Rust の約78%のCPU時間、短い ASCII で約132%、多言語を含む短い行で約224%だった。常駐量の中央値は Mizume が約1.44–1.55 MiB、Rust が約1.64–1.73 MiB。測定入力は両者で共通に扱える文法に絞った。入れ子の上限超過や不正な文字コードの診断は Mizume の回帰試験で照合した。比較では実行ファイルの起動を含め、ビルドやエージェントによる構築費用は別に評価する。 [独立パーサと境界の照合](../../benchmarks/files/test_jsonl_check.py)

多言語の短い行で残る差は、先頭の非ASCII以降の UTF-8 の遷移と、短いトークンを一つずつ進む構文処理の両方を含む。UTF-8 の受理をその遷移から一括で判定できる場合と、読み取りと構文をまとめた場合を区別して測る。同じサイズの行に日本語の位置やトークン数だけを変えた入力を加えれば、二つの費用を切り分けられる。

同じ行の読み取りを、選んだ行を書き出す `jsonl-salvage` にも再利用した。既存の `jsonl-check` を組み直して同じ入力で測ると、CPU時間の中央値は短い ASCII で117.85→120.87 ms、多言語の行で216.70→219.20 ms、長い文字列で13.48→13.51 msだった。読み取り経路を共通化した際の小幅な増加も記録する。 [同じ発行条件での比較](../measurements/jsonl-check/shared-line-reader/results.json)・[選別 CLI](../../apps/jsonl-salvage/README.md)

## 再現

逐次遷移の比較先はコミット `17cb3f2`、区間走査は `cf50c4a`。それぞれの版で [アプリのビルド手順](../../apps/jsonl-check/README.md#ビルド) を実行し、実行ファイルのパスを指定する。ASCII の接頭部のみの列は、逐次版の `valid_utf8` の走査開始を `view_find` の結果へ変更した途中の試作。

```sh
scratch="$(mktemp -d)"
cargo build --release --locked --manifest-path benchmarks/files/jsonl_rust/Cargo.toml \
  --target-dir "$scratch/rust"
python3 -m benchmarks.files.jsonl_runtime "$scratch/results.json" \
  --variant rust "$scratch/rust/release/jsonl-rust" \
  --variant scalar "$SCALAR_JSONL_CHECK" \
  --variant span "$SPAN_JSONL_CHECK"
```
