# C ヘッダーから境界の宣言を作る

エージェントは、C の引数を Mizume のどの値、バイトビュー、資源として扱うかを指定する。Kernel は Clang が解釈したプロトタイプから、スカラーの幅、ポインタの型、長さを値と参照のどちらで渡すか、実際の引数順を取り出す。生成した宣言を上流ヘッダーと合わせて再度 Clang に通し、呼び出し側の SPG も検証する。既存の宣言を更新する場合はインポートの ID が残る。 [操作形式](../PROTOCOL.md#外部の-c-ヘッダーから宣言を作る)・[Clang の構文木](https://clang.llvm.org/docs/IntroductionToTheClangAST.html)

## 実ライブラリでの照合

同じ論理引数を明示する手書きの Mizume 宣言と比べた。LZ4 と Zstandard はヘッダーと照合する編集そのものの非整形 JSON バイト数、zlib は旧条件の照合も指示する発行時の MCP 要求全体を数えた。CI でのヘッダー準備費用、対話の往復、モデルの総トークン数は各数値に含まれない。 [計測データ](../measurements/c-header-bindings.json)

| 対象 | 手書き | ヘッダーから生成 | 生成版で照合した条件 |
| --- | ---: | ---: | --- |
| LZ4 1.10.0 の宣言 | 405 B | 241 B | 旧・新の C 入口を独立の試験で 60 件、改訂した発行計画で 61 件 |
| Zstandard 1.5.5 の二つの宣言 | 344 B | 351 B | 1.5.5・1.5.7 の保持例を各 26 件、両リリースの利用側から各 13 件 |
| zlib 1.2.9 の詳細追加を発行 | 33,323 B | 33,368 B | 保持例 351 件、旧版から引き継いだ 117 件を再検証 |
| zlib 1.3.2 への依存更新を発行 | 784 B | 829 B | 旧版の保持例 351 件を再検証、公開中の各入口を独立の利用側から 126 件ずつ |

LZ4 は `char *`、入力長・出力容量の `int`、スカラーの順序を生成した。Zstandard は `size_t` と、型別名で表された不透明な資源ポインタを解決した。zlib は旧版の `uLong` 系と新版の `z_size_t` 系を同じ SPG 上の型に変換し、従来のインポート ID を維持した。公開観測の結果は各手順で一致した。マクロや可変長引数、範囲外の位置、引数位置の重複を別の試験に入れ、誤ったグループでは作業版を更新しないことを確認した。 [LZ4 の作業](LZ4_COMPATIBILITY.md#上流-c-ライブラリを直接呼ぶ)・[Zstandard の二版](ZSTD_RESOURCES.md#二版の発行)・[zlib の三版](ZLIB_COUNTS.md)・[回帰試験](../../benchmarks/native/test_native_archive.py)

型・幅・物理順の転記は処理系に移せた。LZ4 では指定も短くなった。Zstandard や zlib の場合、資源、二つの長さとバッファー、戻り値の意味は引き続き設計上の指定に含まれ、送るテキストは増えた。同じ型の位置を入れ替えても、生成したプロトタイプの型は一致し得る。利用側の保持例や独立試験はこの種類の誤りを調べる。C/C++ コンパイラはヘッダーを直接読み込めるため、成熟した既存バインディングと比較する際は、型転記だけの有無に加え、意味上の対応、回帰検出までに手で行う仕事と費用を測る。

## CRC32C の公開宣言を生成する

Google CRC32C の公開 C 関数2件と下流レコード関数2件について、Kernel がヘッダーから公開宣言を生成した。エージェント向けの操作では、ヘッダーと C シンボルごとの実装関数 ID を指定する。Kernel が C の符号・幅とバイトビューのポインタ型・長さ位置を取り出し、生成宣言と物理シンボルを Clang で照合する。実行試験では、引数順、書き込み可能性、アセンブラー名、内部リンケージの想定を外れた指定を拒否して確定版を保持した。 [公開操作](../PROTOCOL.md#c-ヘッダーに合う公開宣言を作る)

| 宣言を作る段階 | 型を含む手書き編集 | ヘッダーから生成 |
| --- | ---: | ---: |
| 元の2件 | 285 B | 147 B |
| 下流追加の2件 | 340 B | 161 B |

同じ上流アーカイブを使い、両手順の最終 SPG がバイト単位で一致した。C・C++ の利用側と公開シンボルを照合し、既存 API の852観測と下流 API 追加後の568観測で結果が一致した。アーカイブ側に挿入した故障の発行拒否も一致した。計測は公開宣言を作る編集部分の JSON に限る。ヘッダーの準備、関数 ID の決定、SPG の実装、意味上の役割の確認はこの計測に含めない。 [同一アーカイブでの対比較](../measurements/crc32c-header-exports.json)・[利用側の採点](../benchmarks/CRC32C_BENCHMARK.md#mizume-での導入と改訂の事前検証)

## バイト処理の公開入口を組み立てる

CRC32C の既存公開関数と下流ヘッダーを指定し、通信用と保存用の二つの実装、仮引数、公開宣言を生成した。各入口でヘッダーからペイロードへ更新状態を渡す構築を、38編集・2,670バイトの手組みと1編集・189バイトの生成で照合した。どちらも旧 API の保存例24件と、既存・下流の外部利用側1,420件に合格した。生成版では各入口の委譲先と入力順を保持し、同じ型のビューを二回使う改変を確定前に拒否した。 [使用方法](../PROTOCOL.md#c-ヘッダーからバイト処理の公開入口を作る)・[構築と採点の記録](../measurements/crc32c-pipelines.json)

保存用だけヘッダーを対象外にする構築も、`views:[1]` を指定して同じ1編集で生成した。既存・下流の C 利用側の結果は、保存用だけを改訂する要求に一致した。ここで計測したのは構築操作の JSON 配列のバイト数。エージェントが操作を見つけ、適用し、確定を確認する費用は別の比較で調べる。 [エージェント比較](../benchmarks/CRC32C_BENCHMARK.md#公開入口の構築を引き受ける)

## 保存例のない公開関数も実物とリンクする

stb_image は2020年に画像の上下反転をスレッドごとに指定する入口を追加した。2021年に同じ方針を二つの PNG 設定に適用したとき、うち一つはヘッダーの宣言と実装の公開名が食い違った。ライブラリ単体はビルドできた。2022年に Clang のプロトタイプ警告とともに報告され、2023年に公開名が修正された。 [最初の追加](https://github.com/nothings/stb/commit/eb48fbdcede98f93dab3a5e42ce5b0072b739cf1)・[PNG 設定の追加](https://github.com/nothings/stb/commit/2c8cd33e2eb331f94c27c0cbe79694216f434339)・[報告](https://github.com/nothings/stb/issues/1276)・[修正](https://github.com/nothings/stb/commit/4d160de463003e8e35660eeb1ed4891419dddbdb)

各版の変更していないヘッダーを使い、PNG を有効にした共有ライブラリをビルドした。Mizume の `check-header-link` は、指定したプロトタイプから配布物にリンクできるかを照合した。ライブラリのコンストラクターや対象関数は実行しない。公開宣言を呼ぶ C、C++、Rust の利用側も同じライブラリとリンクした。

| 版 | 対象名 | Mizume・C・C++・Rust のリンク判定 |
| --- | ---: | --- |
| 最初の追加前 | 3 | 合格 |
| 最初の追加 | 4 | 合格 |
| PNG 設定を追加 | 6 | `stbi_set_unpremultiply_on_load_thread` の解決に失敗 |
| 公開名の修正後 | 6 | 合格 |
| 修正後、スレッド固有の設定を無効にする構成 | 3 | プロセス全体の設定に合格。スレッド固有名を要求した対照は拒否 |

Clang の `-Werror=missing-prototypes` も、問題の版で異なる実装名を検出し、ほかの版では合格した。配布物だけでもリンクを検査でき、必要な名前ごとに利用側を手書きする工程を省ける。同じ検査は既存 CI でも用意できる。Linux のバイナリ同士の ABI 比較には Libabigail などを利用できる。この試験の保証範囲は、指定したビルド構成におけるシンボルの解決。スレッド内の値の挙動やメモリ安全性は別の検証となる。 [実測全件](../measurements/stb-header-link.json)・[リンク操作](../PROTOCOL.md#公開ヘッダーで配布ライブラリのリンクを確認する)・[Clang の診断](https://clang.llvm.org/docs/DiagnosticsReference.html#wmissing-prototypes)・[Libabigail](https://sourceware.org/libabigail/manual/abidiff.html)

```sh
python3 -m benchmarks.compatibility.stb_header_link /path/to/stb
```

## 再現

macOS arm64 と Apple Clang を使う。上の各研究に記載した LZ4 のインストール先、タグ取得済みの Zstandard と zlib のリポジトリを指定する。

```sh
cargo build --release --locked
python3 -m benchmarks.compatibility.lz4_c_workflow /opt/homebrew/opt/lz4 --from-header
python3 -m benchmarks.compatibility.zstd_resources /path/to/zstd --shared-archive --from-header
python3 -m benchmarks.compatibility.zlib_count_workflow /path/to/zlib --automatic-inheritance --public-counts inherit --from-header
python3 -m benchmarks.compatibility.crc32c_mizume --checkout /path/to/crc32c --compare-exports
python3 -m benchmarks.compatibility.crc32c_pipelines --checkout /path/to/crc32c
```
