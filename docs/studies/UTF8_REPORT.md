# UTF-8 の検査と観測値を一つのレポートから導く

## 構築と診断の改訂

RFC 3629 のバイト範囲から、文字の途中を区別する10状態の表を作った。同じ SPG の公開関数が入力の妥当性、Unicode スカラー値の数、UTF-16 コード単位数、最初のエラー位置を返す。Kernel が公開関数から一度のファイル走査と出力を構築し、三つの整数を一行ずつ保存する。入力バッファは4 MiB、ファイルの上限は128 MiB。無効な入力には二つの計数値を `-1` として返す。 [RFC 3629 のバイト文法](https://www.rfc-editor.org/rfc/rfc3629#section-4)

継続バイトが不正な場合だけ、エラー位置を文字の先頭から問題のバイトへ変更した。途中で終わる入力には文字の先頭を使い続ける。版を発行するとき、保存済みの妥当性と二つの計数を全入力で証明した。`prefix f0 9f 92 78` に相当する入力で位置は6から9になった。以前は妥当だった `M` を不正とする候補では、1バイトの反例をネイティブ実行で確認し、発行を拒否した。

同じ公開関数から同じ旧版の三つの保持条件を検査する場合は、有限状態の解析を共有できる。Z3 を使わず、各版を交互に9回起動した。厳密な `verify` は中央値0.600秒から0.441秒、ハッシュを照合した発行前検査は0.686秒から0.525秒。返した保持要求 ID は両方式で一致した。 [試行と比較条件](../measurements/utf8/report/verification.json)

## 生成した実行ファイルと成熟した対照

頻出バイト類が連続した範囲であれば、両端を比較して16バイトの同じ類を見つける。不一致が多い入力では、先頭1バイトから範囲外と分かった時点で16バイトの比較を省く。まとまったブロックを正確に処理する表は、予算に収まる4、3、2バイトのいずれかを使用する。どちらも元の一バイト遷移の合成から導く。 [区間境界で範囲の内外を確認する試験](../../benchmarks/file_folds/test_copy_schedule.py)

macOS arm64 上で約48 MiBの通常ファイルを使い、各方式を11回ずつ順序を入れ替えて起動した。すべての計時で同じ三行の出力を確認した。Mizume の並列版は最大4ワーカー、対照は公式ライブラリまたは標準ライブラリで逐次に処理し、同じ4 MiBのバッファ上限を使う。C++ は simdutf 9.5.0、Rust は標準の UTF-8 検査と文字数計算を使う。数値はプロセスの実時間の中央値を ms で示す。 [全試行](../measurements/utf8/report/native.json)・[simdutf 9.5.0](https://github.com/simdutf/simdutf/tree/v9.5.0)・[Rust の UTF-8 エラー位置](https://doc.rust-lang.org/std/str/struct.Utf8Error.html#method.valid_up_to)

| 入力 | 逐次生成 | 並列生成 | simdutf | Rust |
| --- | ---: | ---: | ---: | ---: |
| ASCII | 54.94 | 9.23 | 9.28 | 18.78 |
| ASCII が中心 | 56.05 | 10.11 | 9.64 | 19.02 |
| 多バイトが中心 | 92.89 | 31.94 | 13.41 | 71.91 |
| 末尾に不正なバイト | 55.73 | 9.71 | 9.39 | 17.91 |

3条件では並列生成版と simdutf の時間が近かった。多バイトが中心の場合は並列生成版が約2.4倍の時間を要した。比較軸はローカルファイルの実行性能で、既存エージェントの開発時間・トークン・手戻りの費用は測っていない。

## 直近のバイトから次の検査を導く試作

同じ SPG の遷移表から、直近3バイトで次の妥当性を判定する条件と、完了時の計数を文字の先頭で加算する方法を抽出した。表と抽出した計算を同時に追跡し、到達可能な251状態を使って3,012件の遷移を全バイト類で確認した。最初に失敗するバイト、終端の可否と妥当な入力での計数が一致した。継続バイトの制限や UTF-16 の追加単位を落とした候補は拒否した。

独立した Python の UTF-8 判定を使い、バッファ境界とワーカー境界を含む941入力を9条件で再生した。8,469件の結果が一致し、入力上限を超えた9条件で既存出力が保たれた。

同じ計算を16バイトずつ独立に処理する、4ワーカーの実験実行ファイルを生成した。多バイトが中心の場合は11.09 ms、残る3条件では11.19～11.21 ms。これは専用の試験ドライバーでの値。標準のファイル実行環境で同じ読み込みと出力の意味を保つ生成方式は研究課題に残る。 [全試行](../measurements/utf8/report/native.json)

## 受理範囲を広げる改訂

ASCII だけを受理した版から、RFC 3629 の UTF-8 を受理する版へ変更した。旧版が受理した入力で、受理と承認されたすべての出力を保持する条件を一つ保存した。Kernel が受理を表す真偽値と結果レコードの対応を読み、個別の保持条件を列挙せずに発行を検査した。

旧版が受理した `M` を拒む候補と、`M` の UTF-16 単位数を変える候補には、同じ1バイトの反例が得られた。受理範囲を狭める検査を逆向きに適用すると、新たに受理する `c2 80` が反例になった。反例は両版のネイティブ実行で照合した。発行に使う条件で指定した方向をその場で変える編集も拒否した。

旧版からの拡張を検査する条件だけでは、新たに許す入力を指定できない。対象とする RFC の受理フィールドとの一致を別に保存した。両方の条件を使うと、旧版の互換性を維持したまま `ff` を追加で受理した候補も発行を拒否した。 [発行時の条件と試験結果](../measurements/utf8/domain/results.json)・[操作仕様](../PROTOCOL.md#受理範囲の改訂で既存の結果を引き継ぐ)

## 研究ブランチでの再現

`benchmarks.file_folds.utf8_report` は構造操作からプログラムを作り、`--fixtures` で境界を含む入力を照合する。`--local` は別の実験ドライバーを組み立てる。C++・Rust との計時では、それぞれ `--cpp`・`--rust` にビルド済みの対照を指定する。 [再現する構築器](../../benchmarks/file_folds/utf8_report.py)

```sh
cargo build --release --locked
python3 -m benchmarks.file_folds.utf8_report target/release/mizume --fixtures --local
python3 -m benchmarks.file_folds.domain_compatibility_cases target/release/mizume
```

C++ の対照は simdutf v9.5.0 を静的にビルドし、そのヘッダーとライブラリを指定する。Rust の対照は標準ライブラリだけで組み立てる。 [simdutf のコード](https://github.com/simdutf/simdutf/tree/v9.5.0)

```sh
clang++ -std=c++17 -O3 -Wall -Wextra -Werror -I "$SIMDUTF_SRC/include" \
  benchmarks/file_folds/utf8_stream.cpp "$SIMDUTF_BUILD/src/libsimdutf.a" -o "$STUDY_TEMP/utf8-cpp"
rustc --edition=2024 -C opt-level=3 -C target-cpu=native -D warnings \
  benchmarks/file_folds/utf8_stream.rs -o "$STUDY_TEMP/utf8-rust"
python3 -m benchmarks.file_folds.utf8_report target/release/mizume --fixtures --local \
  --cpp "$STUDY_TEMP/utf8-cpp" --rust "$STUDY_TEMP/utf8-rust" --trials 11
```
