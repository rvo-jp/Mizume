# 同じ SPG から複数の既存コマンドと新コマンドを配布する

dos2unix の公開動作を題材に、改行集計と変換の二つの独立した改訂を、一つの確定版から配布する試作を行った。集計では 7.5.2 が末尾の改行種別を追加した。変換では 7.5.3 のバイナリ入力の終了値変更を 7.5.4 が取り消し、7.5.5 が厳格な挙動を選べるようにした。7.5.4 の空ファイルは成功を返しながら既存の出力を維持し、7.5.5 は空の結果を書いた。各版は公式ソースから同じ Clang で再ビルドし、制御した345入力で確認した。 [公式の公開履歴](https://waterlander.net/dos2unix/#news)・[マニュアル](https://dos2unix.sourceforge.io/dos2unix/man1/dos2unix.htm)・[上流五版の実測](../measurements/dos2unix/upstream.json)

## 試作の境界

SPG の名前付き実行入口は公開名と関数 ID を指す。終了値とファイルの保存例、読取り容量は実行入口の ID を対象にする。同じ関数の異なる公開入口に別々の容量を適用できる。関数の作用条件は従来どおり呼び出し経路を辿って検査する。

発行コマンドは確定版の名前付き入口を列挙し、各入口で保持例を実行する。現行の保持証明を確認し、実行したバイナリのハッシュ、入口と関数の ID、SPG の識別値を一つのアーカイブに書く。同名のアーカイブが既にある場合は発行を拒否する。承認した Git コミットを指定した場合は、旧入口の公開名と旧保存例を再検証する。別のツールでの旧ファイルの展開や、配布場所の更新はこの操作の範囲に含まない。 [シェルの入口](../../src/main.rs)・[配布物の構築](../../src/native/bundle.rs)

## 二つの独立した改訂

初版は改行三種の件数と、ペアに指定したファイルの変換を提供する。末尾の種別の保存先がない初版から、別々の Git 作業枝で次の二件を変更した。

- 古い集計の出力を保持し、末尾の改行種別を出す新しい入口を加えた。初期値、走査状態、公開レコードと新しい出力を追加した。Kernel は旧入口の出力投影を更新した。旧レコードの三つのフィールドは、全入力で元の結果との一致を検証した。
- 変換対象がバイナリなら出力を残して終了値を1にする入口を追加した。元の入口は終了値0を返す。両入口は同じ変換関数を使い、名前付き入口で使う方針を分けた。

初版の組み立ては270件の構造編集、二つの改訂は51件と16件。Git の構造統合は15件の ID を割り当て直し、旧版と現行の検証を通した。この件数は用意した構築器への作業移管を示す。構築器の設計と、モデルの費用は別に測る。

初版は2入口で690件、統合版は4入口で1,380件のネイティブ照合に合格した。各入口で入力容量を超えたときの既存の出力も確認した。旧変換の実行ファイルはハッシュが一致した。旧集計は内部状態が増えてハッシュが変わり、同じ公開結果を確認した。試験は入力をファイルで受ける ASCII の部分仕様で、バイナリの代表条件には NUL を使った。集計の出力は数値に正規化して比較した。 [統合と発行の記録](../measurements/dos2unix/bundle.json)

## 保存例が見逃した二つの変更

通常の `q` を CR と分類する候補は、現行のファイル例8件に合格した。結果の保持条件は `q` だけを含む入力で Mac 改行件数が0から1になることをネイティブで確認し、アーカイブの生成を拒否した。

旧変換が同じ動作のまま別名になる候補は、現行の例だけで通過した。承認版を追加で指定すると、元の変換名に対する3例を新しい成果物へ対応付けられず、配布を保留した。両条件を独立して確認できることが、複数の公開入口を一つの変更で運用する際の検証範囲になる。Rust と C++ でも、公開名を記録した配布検査と、旧版との独立した照合を使える。導入・維持の費用、配布や事前検証の共通化、異なる入力形式への一般性は未比較。

## 失敗時の出力を維持する

厳格な変換が失敗を決めた後で保存を要求する故障を加えた。同じ出力への書き込みなのでパスの許可条件には合い、保存例の出力比較が発行を拒否した。成功時に出力する条件を一件追加すると、故障のある変換本体を変えずに、保存例と、上流との345件の比較に合格した。名前付き入口と既存の単一実行入口を使う試作の両方で確認した。

条件の適用範囲は、一度の実行中で一箇所の出力と、由来を確認できるファイル操作。処理系は書き込む内容を保持し、入口から戻った終了コードが0のときに最後の内容を置換する。途中の書き込み要求の後にエラーを返す例、不正なバイト値、読み取りエラー、出力先がディレクトリだった場合を比較した。承認版を使うと、成功例が通過したまま条件だけを外す候補も拒否できた。 [名前付き入口での実測](../measurements/dos2unix/output-transaction.json)・[単一実行入口での実測](../measurements/dos2unix/default-entry-output.json)・[再現コード](../../benchmarks/files/dos2unix/output_transaction.py)

## 一つの条件で200の書き込み経路を変更する

現行の単一実行入口を使い、200の関数がそれぞれ選べる書き込みを構築した。選ばれた関数は出力へ値を書き、入口は指定された終了値を返す。成功時の発行条件を一件登録してから再生成すると、すべての経路で成功時に所定の値を書き、失敗時に既存ファイルを保った。登録の前後で各400実行を確認した。保護対象と別の引数に書く201番目の呼び出しは、診断にその呼び出しと引数を示して確定を拒否した。拒否時には SPG と既存の実行ファイルを保持した。Mizume 内での作用伝播と実行時の保証の検査で、他の方式で同等の方針を組み込む費用は未測定。 [測定結果](../measurements/output-publication/writers.json)・[再現コード](../../benchmarks/files/output_transaction_scale.py)


## 作用の条件と独立した改訂を統合する

200の書き込みがある版から、既存の出力を保護する変更と、書き込みを一つ追加する変更を別の Git ブランチに作った。追加側は同じ出力を選ぶ版と別の出力を選ぶ版をそれぞれ発行できた。条件を保存したブランチへ統合すると、別出力の候補は呼び出し位置を付けて拒否し、確定版および既存の実行ファイルは同じだった。同じ出力への統合では識別子の衝突を一つ処理して統合し、402実行で終了値とファイルを照合した。 [統合の記録](../measurements/output-publication/branch-merge.json)・[再現コード](../../benchmarks/files/output_transaction_merge.py)

同じ200の書き込みを、専用の引数型と共有の出力操作を持つ Rust でも用意した。保留を有効にするだけで、前後の各400実行が一致した。201番目の関数へ別の役割の引数を渡す変更は、Rust の型検査も拒否した。外側で標準ライブラリを直接呼び出す別出力は、この Rust の型の境界を通らずコンパイルされた。Mizume は文書化したファイル作用全体の条件を発行時に検査できる。初回に Rust の型と共有出力操作を整える費用、同等の静的検査を統合する費用、既存コードの改訂でエージェントが負担する費用は未測定。 [Rust の実行記録](../measurements/output-publication/rust-control.json)・[再現コード](../../benchmarks/files/output_transaction_rust_control.py)


## 出力を最後に一回だけ書く費用

2 MiBの入力へ1バイトを加えて保存する操作を、1回と24回で比較した。同じ出力を独立に照合した後、各条件を9回、実行順を変えて測った。24回の保存では、毎回ファイルを置換する版のCPU時間中央値が21.34 ms、成功時に最後の内容を書く版が5.30 ms、バッファの再利用も有効にした版が3.51 msだった。最初からループ後の一回だけ保存するよう書いた対照は3.90 ms。保留版のピーク常駐量は7.44 MiBから5.39 MiBになり、対照は5.41 MiBだった。1回の保存でも再利用版は対照とほぼ同じだった。この試験は既存の保存操作を実行時に集約する費用を測っており、言語間の優位性や開発費用は対象外。 [測定記録](../measurements/output-publication/cost.json)・[再現コード](../../benchmarks/files/output_transaction_cost.py)


保留版と再利用版の両方で、二つのバッファへの追記、切り詰め、保存、書き込み可能なビューを使った更新を組み合わせた。保存した時点の内容を保持する独立の Python モデルを採点に用いた。ビューで書き換える場合と、接頭辞を再利用できる場合について、出力の初期状態と実行の終了値を変えた計1,024実行が一致した。 [再現コード](../../benchmarks/files/output_transaction_traces.py)


## 再現

公式 Git のタグを固定して `dos2unix` サブディレクトリを展開する。成果物は `BUILDS/<version>/dos2unix/dos2unix` に置く。

| 版 | コミット |
| --- | --- |
| 7.5.1 | `9675e7aea32653e1c10ef027eb55d89f3c48ec1f` |
| 7.5.2 | `c16a0b31a64c7eb6b2d76960e5144732b57f2993` |
| 7.5.3 | `9df44447947a7b311c62ea0383be94080edcaf85` |
| 7.5.4 | `dd37537e5fe03ac123aca9a9c944ef87fb998dcd` |
| 7.5.5 | `54524999eece4e9ad0dab580c79b02855fc85028` |

```sh
make ENABLE_NLS= CC=clang dos2unix
cargo build --release --locked
python3 -m benchmarks.files.dos2unix.upstream BUILDS
python3 -m benchmarks.files.dos2unix.bundle_study target/release/mizume BUILDS
```

[公式のソースリポジトリ](https://git.code.sf.net/p/dos2unix/dos2unix)・[試作の回帰試験](../../benchmarks/files/test_executable_bundle.py)

出力を成功時まで保留する試作は次のように再現する。

```sh
python3 -m benchmarks.files.dos2unix.output_transaction target/release/mizume BUILDS
python3 -m benchmarks.files.dos2unix.output_transaction /path/to/single-entry/mizume BUILDS --default-entry
```

200の経路を確認する場合は、現行の単一実行入口を使う処理系を指定する。記録はコミット `5a7bd85` の macOS arm64 版で得た。

```sh
python3 -m benchmarks.files.output_transaction_scale /path/to/mizume
```

```sh
python3 -m benchmarks.files.output_transaction_merge /path/to/mizume
python3 -m benchmarks.files.output_transaction_rust_control /path/to/libtempfile.rlib
```

Rust の対照では、使用する Rust と同じツールチェーンでビルドしたロック済みの `tempfile` を指定する。

メモリとCPU時間の比較は、初期保留版と再利用を含む版をそれぞれ指定する。

```sh
python3 -m benchmarks.files.output_transaction_cost /path/to/initial-build \
  --optimized /path/to/reused-output-build --rounds 9
```

```sh
python3 -m benchmarks.files.output_transaction_traces /path/to/initial-build /path/to/reused-output-build
```
