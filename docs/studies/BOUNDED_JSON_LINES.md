# JSON Lines の行借用と範囲走査

`jsonl-check` は読み取り窓から各行を借り、文字コードと文法を検査する。窓内の行はコピーせず、窓をまたぐ行だけを一時領域へ集める。入れ子の状態は64要素の局所配列に保存する。各行を借りる表現を選んだことで、JSON の検査を通常の関数として再利用できた。読み取り状態として同じパーサを直接ファイルにかける構成なら、窓をまたぐ行の一時領域と一部の読み直しを省ける可能性がある。長さの検査、診断の優先順位、入れ子の状態と EOF の扱いを同じにした比較が必要になる。 [借用と容量](../DESIGN.md#一行ずつ借りる読み取り)・[CLI の契約](../../apps/jsonl-check/README.md)

## バイトごとの検査を減らす

バイトごとの構造から作った最初の実行ファイルは、長い文字列で状態が変わらない間も遷移表を読み、さらに UTF-8 の検査で同じ範囲を訪れていた。先に `view_find` で最初の非ASCIIバイトを調べると、文字コードの遷移をそこから始められる。構文側は文字列中の制御文字、引用符、バックスラッシュを `view_find` で探し、それ以前の範囲を飛ばす。エスケープ処理と文法の結果は同じ遷移表のまま。コンパイラがベクトル操作と末尾の範囲検査を生成する。 [範囲と反復の意味](../DESIGN.md#回数を範囲で指定する反復)

文字列の区間探索は、字句表に「文字列の継続」と同じ遷移を返さないバイトを問い合わせて生成するようにした。制御文字、引用符、バックスラッシュの集合を別の規則として保存せず、検査と探索が同じ字句表を使う。約64 MiBで同じ出力を照合した試行では、検査・抽出の各入力のCPU時間差は1%未満だった。 [区間を導く方式](CSV_RECORD_CONTRACT.md#文法の遷移から読み飛ばす区間を導く)

macOS arm64、約64 MiBずつ、CPU時間の中央値（ms）。Rust は128 KiBの `BufReader` と `memchr` で行を借り、`str::from_utf8` と `serde_json::from_str::<IgnoredAny>` で文法を検査する。両方が値の木を構築せず、各試行で終了値と標準出力・標準エラーを照合した。各列は実行順を入れ替えて7回測定し、最初の1回を別に実行した。Clang 21.0.0、rustc 1.96.1、serde_json 1.0.154を使用した。 [全試行・CPU時間・経過時間・常駐量](../measurements/jsonl-check/bounded-scan/results.json)・[対照実装](../../benchmarks/files/projection_rust/src/bin/jsonl-rust.rs)

| 入力 | Rust | 逐次遷移 | ASCII の接頭部を先読み | 文字列の区間も飛ばす |
| --- | ---: | ---: | ---: | ---: |
| 短い ASCII の行 | 89.57 | 449.73 | 221.90 | 118.53 |
| 多言語を含む短い行 | 94.27 | 460.07 | 328.78 | 211.07 |
| 長い ASCII の文字列 | 16.82 | 500.97 | 225.01 | 13.14 |

採用した区間走査は、長い文字列で Rust の約78%のCPU時間、短い ASCII で約132%、多言語を含む短い行で約224%だった。常駐量の中央値は Mizume が約1.44–1.55 MiB、Rust が約1.64–1.73 MiB。測定入力は両者で共通に扱える文法に絞った。入れ子の上限超過や不正な文字コードの診断は Mizume の回帰試験で照合した。比較では実行ファイルの起動を含め、ビルドやエージェントによる構築費用は別に評価する。 [独立パーサと境界の照合](../../benchmarks/files/test_jsonl_check.py)

## 文字コードの検査を分けて測る

生成済みの構文検査に対して、UTF-8 検査を省く計測用の版を作った。比較対象は完全に妥当な入力に限った。多言語の短い行では、CPU時間が213.10 msから94.11 msに下がり、同じ試行のRustは95.65 msだった。この差から、構文処理を作り直す前に文字コードの検査を改善する価値があると判断した。 [検査を分けた全試行](../measurements/jsonl-check/derived-utf8/results.json)

型付きのUTF-8状態を一バイトずつ更新する関数を、借りた範囲に一度適用する `fold_view` に置き換えた。コンパイラが列挙型の全状態と0〜255の全バイトで更新を計算し、同じ更新を参照表へまとめる。ASCIIの先頭区間は初期状態を変えない遷移を見つけて飛ばす。元のUTF-8規則を共有したまま、標準モジュール全体で9ノード減った。 [畳み込みの意味](../DESIGN.md#c-から呼べる動的ライブラリ)・[標準モジュール](../../stdlib/README.md#utf8)

| 入力 | Rust | 変更前 | 参照表のみ | 参照表と先頭区間の探索 |
| --- | ---: | ---: | ---: | ---: |
| 短い ASCII の行 | 87.72 | 116.81 | 202.55 | 117.55 |
| 多言語を含む短い行 | 94.94 | 211.18 | 189.07 | 134.32 |
| 長い ASCII の文字列 | 17.26 | 13.51 | 140.32 | 13.28 |

単位はCPU時間の中央値（ms）。参照表と先頭区間の探索を採用し、多言語の短い行で変更前の約64%になった。二バイトをまとめた表の試作は別の対比較で多言語の行を143.74→127.56 msに短縮した。短いASCIIでは137.08→141.23 msで、処理系にバイト分類と二種類の表を加える費用に見合う用途は今回確認できなかった。採用した処理系は単一バイトの表で、動的な初期値では元の逐次更新を使う。 [参照表と試作の全試行](../measurements/jsonl-check/derived-utf8/results.json)

同じ行の読み取りを、選んだ行を書き出す `jsonl-salvage` にも再利用した。既存の `jsonl-check` を組み直して同じ入力で測ると、CPU時間の中央値は短い ASCII で117.85→120.87 ms、多言語の行で216.70→219.20 ms、長い文字列で13.48→13.51 msだった。読み取り経路を共通化した際の小幅な増加も記録する。 [同じ発行条件での比較](../measurements/jsonl-check/shared-line-reader/results.json)・[選別 CLI](../../apps/jsonl-salvage/README.md)

## 再現

逐次遷移の比較先はコミット `17cb3f2`、区間走査は `cf50c4a`。それぞれの版で [アプリのビルド手順](../../apps/jsonl-check/README.md#ビルド) を実行し、実行ファイルのパスを指定する。ASCII の接頭部のみの列は、逐次版の `valid_utf8` の走査開始を `view_find` の結果へ変更した途中の試作。

```sh
scratch="$(mktemp -d)"
cargo build --release --locked --manifest-path benchmarks/files/projection_rust/Cargo.toml \
  --target-dir "$scratch/rust"
python3 -m benchmarks.files.jsonl_runtime "$scratch/results.json" \
  --variant rust "$scratch/rust/release/jsonl-rust" \
  --variant scalar "$SCALAR_JSONL_CHECK" \
  --variant span "$SPAN_JSONL_CHECK"
```

## 値を借りたまま項目を取り出す

`jsonl-get` の最初の版は一行の構文を確認し、別の走査で値の位置を得てその範囲を出力に渡した。数値や入れ子の値を構築する必要がない。エスケープを復号したキーを比較し、同じキーが複数ある場合は行を省く。独立したJSONパーサで項目境界を推定し、生成した実行ファイルの出力バイトと照合した。 [アプリの挙動](../../apps/jsonl-get/README.md)・[境界と照合の試験](../../benchmarks/files/test_jsonl_get.py)

Rust の対照は自前の JSON 文法を持たず、`serde_json` のマップを一度走査する処理で、必要なメンバーを借用の `RawValue` として取り出す。どちらも128 KiBの読み取り窓と16 KiB程度の出力バッファを使い、同じディレクトリの一時ファイルから宛先を置換する。比較した約64 MiBの入力は、検査の共通部分を評価するため有効な JSON に絞った。7試行の出力、終了値、件数、宛先のSHA-256を照合した。 [Rust対照のコード](../../benchmarks/files/projection_rust/src/bin/jsonl-get-rust.rs)・[入力と各試行](../measurements/jsonl-get/borrowed-members/results.json)

| 入力 | Rust | Mizume | 有効な入力だけを使う構文検査の省略対照 |
| --- | ---: | ---: | ---: |
| 短いASCIIの行 | 139.18 | 395.14 | 245.81 |
| 多言語とエスケープされたキー | 142.54 | 363.69 | 212.05 |
| 長い値を含む行 | 32.45 | 31.23 | 26.35 |

単位はCPU時間の中央値（ms）。長い値では同程度で、短いASCIIの行では約2.84倍、多言語の行では約2.55倍だった。構文検査の費用を除いた対照でも短い行では差が残るため、検査と抽出の走査を共有する設計は、項目境界を求める費用も同時に検証する。省略対照は保存条件の対象から外した計測用の作業版で、有効だと分かっている共通入力でだけ使った。 [経過時間と常駐量を含む試行](../measurements/jsonl-get/borrowed-members/results.json)

再現にはコミット `3a655bc` で [Mizumeの実行ファイルを発行](../../apps/jsonl-get/README.md#ビルド)し、同じ処理で出力を照合する。省略対照を再現する場合は、発行済みのSPGを一時領域へ複製し、`member_span` の文法検査を行う分岐条件だけを真に替え、その呼び出しと引数を除いて開発ビルドする。

```sh
work="$(mktemp -d)"
cargo build --release --locked --manifest-path benchmarks/files/projection_rust/Cargo.toml \
  --target-dir "$work"
python3 -m benchmarks.files.projection_runtime "$work/results.json" \
  "$MIZUME_JSONL_GET" "$work/release/jsonl-get-rust"
```

## 一度の構文走査で項目の両端を得る

構文上の状態から、深さが1のオブジェクトでキーが始まる位置、値が始まる位置、値の後の空白や区切りを得る。キーの比較はエスケープがない場合にバイト範囲の比較を使う。エスケープがある場合は復号して比較する。指定名が複数あるときや、後続の値が壊れているときは、候補の範囲が得られていても行を採用しない。同じ構文走査を持つ `json` に `check_json` と `member_span` を置いた。UTF-8 の検査は両者で同じ別の走査を使う。

| 入力 | Rust | 変更前 | 統合後 |
| --- | ---: | ---: | ---: |
| 短いASCIIの行 | 136.38 | 391.91 | 229.87 |
| 多言語とエスケープされたキー | 147.67 | 370.37 | 232.07 |
| 長い値を含む行 | 32.50 | 30.13 | 27.70 |

単位は約64 MiBの入力でのCPU時間中央値（ms）。短い行は変更前より約37〜41%短く、同じ試行のRustの約1.57〜1.69倍だった。長い値では両方式とも30 ms前後だった。検査専用では、短いASCIIが118.24→118.97 ms、多言語が141.31→140.90 ms、長い値が13.04→12.95 ms。抽出のための分岐の追加による、検査専用実行ファイルでの変化は1%未満だった。 [項目抽出の全試行](../measurements/jsonl-get/shared-parser/projection.json)・[検査専用の出力と時間](../measurements/jsonl-get/shared-parser/validation.json)

終端を後続の区切りから空白を逆にたどって求める試作は、一部の短い入力でわずかに速かった。空白を含む構文の通過中に終端を記録する構造を採用した。空白が長い場合の再走査と私有の位置探索関数が省け、共有の標準グラフは1581から1562ノードになった。空白が読み取り窓をまたぐ行、引用符と括弧が値に含まれる行、抽出候補より後で構文エラーになる行も独立パーサと照合した。 [境界の試験](../../benchmarks/files/test_jsonl_get.py)

旧 `jsonl-check` に `update_module` を適用し、入口と保存条件のIDを保って11件を再検証した。処理系がモジュールの全定義を取り込むため、この変更では検査専用の保存グラフに796ノードが追加され、12ノードが更新された。新しい項目抽出コンポーネントは `json` の公開入口を指定する。モジュールを統合したため、旧 `json_members` を指定したコンポーネントはその依存指定の更新が要る。CSVとUTF-8だけを使うCLIの依存指定は同じままで発行できる。

`check_json` の通常の依存辺だけをたどると、統合前の224ノードから統合後の965ノードへ増えた。同じ二版で、所有モジュールを含む固定範囲は331から1151だった。統合後に公開関数を一つだけ選ぶ場合、少なくとも965ノードに到達するため、選択式の取り込みで省けるのは最大186ノード。`check_json` が共有パーサを呼び、静的な偽の引数で項目観測を無効にする構成なので、公開関数を選ぶだけでは観測用の内部呼び出しもたどる。LLVM の実行用最適化はこの引数を利用できる。保存量や照会の費用に差が出るかをまず測り、必要なら観測の有無を構造上の依存に反映する設計を比較する。 [到達範囲と元のスナップショット](../measurements/jsonl-get/shared-parser/module-footprint.json)・[依存の固定](../PROTOCOL.md#別の-spg-からモジュールを取り込む)

抽出の比較は上の再現コマンドに `--variant two_pass "$PREVIOUS_JSONL_GET"` を足す。旧版は `3a655bc`。検査専用は `benchmarks.files.jsonl_runtime` に、それぞれの版で発行した `jsonl-check` と `jsonl-rust` を指定する。

## 指定した値だけ置換する

`jsonl-redact` は同じ項目探索を使い、入力行をまたぐ状態に行番号と件数を保つ。選んだ値の両端を渡すと、ランタイムが接頭部、置換列、接尾部を順に一時ファイルへ書く。規則が行を拒否した場合の状態を観測できるようにした。容量超過や入出力の失敗では、行を拒否したという診断を作らない。 [CLI の条件と発行](../../apps/jsonl-redact/README.md)

行の状態に項目探索の公開レコードを一つのフィールドとして保持できるようにした。値の両端と診断をアプリ側で個別に宣言・初期化する必要がなくなり、コンポーネントは157から152ノードに減った。両版で15件の発行条件を通した。入れ子にした型の公開配置が変われば依存更新は拒否する。公開フィールドをIDで選ぶ保存例と値の全入力比較では、宣言順が変わっても同じ結果を照合できる。 [レコードの設計](../DESIGN.md#レコード型とフィールドの同一性)・[版の更新を含む試験](../../benchmarks/migration/test_records.py)

同じ約64 MiBの入力で、書式まで保持する Rust の対照と比較した。Rust は `serde_json` の `RawValue` で選んだ値を借り、残りのバイトを同じ行から書く。両者は一時ファイルから宛先を置換し、各試行の件数、終了値、標準エラー、宛先のSHA-256を照合した。対象は両実装が同じ規則で扱える有効な入力。深さや不正なUnicodeに関するすべての境界は、Rust対照のこの計測の範囲外。 [Rustの対照](../../benchmarks/files/projection_rust/src/bin/jsonl-redact-rust.rs)・[全試行](../measurements/jsonl-redact/borrowed-splice/results.json)

| 入力 | Rust | Mizume |
| --- | ---: | ---: |
| 短いASCIIの行 | 244.21 | 370.67 |
| 多言語とエスケープされたキー | 262.32 | 399.00 |
| 長い値を含む行 | 29.99 | 25.67 |

単位はCPU時間の中央値（ms）。短い行で Mizume はRustの約1.52倍、長い値を含む行では約0.86倍。空白やキーの表記を残す処理を、借用の行・型付きの観測・範囲の置換から組み立てられた。

再現時は [Mizumeの実行ファイルを発行](../../apps/jsonl-redact/README.md#ビルド) してから、同じ作業環境でRust対照をビルドする。

```sh
work="$(mktemp -d)"
cargo build --release --locked --manifest-path benchmarks/files/projection_rust/Cargo.toml \
  --target-dir "$work"
python3 -m benchmarks.files.projection_runtime "$work/results.json" \
  "$MIZUME_JSONL_REDACT" "$work/release/jsonl-redact-rust" --operation redact
```
