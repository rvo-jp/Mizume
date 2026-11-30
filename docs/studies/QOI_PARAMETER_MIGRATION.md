# 公開した旧引数を保ちながら型をまとめる
<!-- authority: unknown -->

QOI の `qoi_desc` は、画像の幅、高さ、チャンネル数、色空間をまとめる。これを題材に、5 個のスカラー引数でヘッダーの指定位置を返す既存 API のうち、画像の4項目を `ImageSpec` にまとめる変更を試した。公式 QOI 実装で実際に画像をエンコードし、先頭14バイトを独立の期待値にした。移行対象の呼び出し元は試験用に作成した。 [QOI の固定コミット](https://github.com/phoboslab/qoi/blob/ffb2d2cb74a1de60819b21b939f7209aa53e91c1/qoi.h)・[操作仕様](../PROTOCOL.md#連続する引数をレコードにまとめる)

## 対象範囲と旧 API の維持

エージェントに相当する入力は、旧関数、引数とフィールドの対応、新しい入口名、移行するモジュール。Kernel は新旧の境界を組み立て、元の本体を引き継ぎ、該当モジュールに属する直接呼び出しを一括で変更した。最大規模では呼び出し元253件のうち200件を移行した。別モジュールから旧関数を使う50件と、同じ名前の別関数を呼ぶ3件は元の参照を保持した。レコードの格納順を引数順と逆にした試験では、引数式からバッファへ書き込む順番も維持した。 [引数の評価順と旧宣言の試験](../../benchmarks/migration/test_records.py)

| 移行する呼び出し | MCP の構造編集 | MCP 要求 | 利用側の各入口での検査 |
| ---: | ---: | ---: | ---: |
| 8 件 | 1 件 | 615 B | 196 件 |
| 64 件 | 1 件 | 616 B | 1,162 件 |
| 200 件 | 1 件 | 616 B | 3,542 件 |

旧スカラー関数の14例をレコード入力へ変換し、新旧の直接例と旧 C 入口を合わせて `apply` で42件に合格した。その後、旧 C 入口、各モジュールの呼び出し元、新 API に意味上のフィールドを渡す独立した利用側の3経路を照合した。200件の試行では各経路3,542件、計10,626件で Mizume・Rust・C++ の結果が一致した。 [検査数と要求サイズ](../measurements/qoi/qoi-parameter-migration.json)

## 既存ツールで同じ変更を行う

対照では Rust の rust-analyzer、C++ の clangd で旧関数への参照を取得し、指定モジュールの参照位置だけをスクリプトで書き換えた。両方とも200件を一括変更でき、範囲外の呼び出しを保持した。新旧 API の実装を移し、指定位置から構文を変換する方法を、試験用のソースに合わせて用意した。今回の Mizume `apply` の所要時間と起動直後の言語サーバーで参照だけを取得する時間は、対象作業と準備状態が異なる。開発時間やモデル総トークンの優位性は、同じ要求と利用可能な自動化を渡す比較で判定する。 [rust-analyzer の機能](https://rust-analyzer.github.io/book/features.html)・[clangd の参照機能](https://clangd.llvm.org/features#cross-references)

## 同じ型のフィールドに残る判断

発行後の変更で旧入口が幅と高さを交換すると、Mizume は保持した委譲の対応表で確定前に拒否した。同じ変更を加えた Rust・C++ 版はコンパイルに通り、独立した利用側の旧 API 検査で両方とも608件の差を検出した。対照の CI も同じ試験で不正な発行を防げる。

最初の移行指示で幅と高さの対応を逆に指定した場合、Mizume は旧入口と移行した呼び出しを一貫して変換したため、旧来の観測はすべて合格した。新 API をフィールド名の意味から使う独立した利用側では510件が不一致だった。Kernel は指定された対応を後続版でも守る。初回の対応の意味は、既存の型と独立した利用例などの基準で確かめる必要がある。

旧仮引数とレコードのフィールドに共通の名前と型がある場合、Kernel がその対応を決められる。QOI の200件でフィールド ID を省略すると、幅と高さを名前で区別し、同じ10,626件に合格した。要求は616バイトから589バイトになった。名前か型が一致しない場合は、自動で結び付けず対象の仮引数を返す。初回の対応を形式的に決められる範囲は、合意した名前と型を両方の宣言が持つ場合。 [名前から対応した測定](../measurements/qoi/qoi-named-parameter-migration.json)・[対応しない入力の試験](../../benchmarks/migration/test_records.py)

## 移行後の呼び出し方針を保持する

200件の移行後、選択したモジュールで旧関数を直接呼ぶことを禁止した。規則を追加した MCP 要求は502バイト。旧呼び出しを一つ戻す変更は、出力を照合する10,626件がそのまま合格する一方、Kernel は呼び出しと所属関数の ID を返して確定を拒否した。旧条件を緩める編集と一緒に送っても、`preserve_from` に指定した版の条件に反するので発行しなかった。別コミットで承認した一つの関数にだけ例外を加えると発行でき、別の関数での同じ変更は引き続き拒否した。 [発行の照合](../measurements/qoi/qoi-call-scope.json)・[呼び出し方針の仕様](../PROTOCOL.md#モジュール内の旧関数の直接呼び出しを制限する)

Rust は旧関数の `deprecated` とモジュールの `deny`、C++ は `deprecated` と Clang の診断指定を使うと、同じ直接呼び出しをコンパイルで拒否できた。どちらも関数単位の例外を設定でき、同じ旧入口と新入口の試験に合格した。この試験で確認した Mizume の工程は、承認済みの条件の照合を、実装の検査やネイティブ成果物の発行と同じ操作で行うこと。ソース方式でも CI で独立した承認条件を照合できる。承認の管理費用や実際のエージェントが条件を付け忘れる頻度は未計測。 [Rust のリント属性](https://doc.rust-lang.org/stable/reference/attributes/diagnostics.html)・[Clang の診断レベル](https://clang.llvm.org/docs/UsersManual.html#controlling-diagnostics-via-pragmas)

### 確定済みの委譲から違反を修復する

型付き API と旧入口の委譲がある版を作り、既存の200件は引き続き旧入口を使う状態から始めた。モジュールを指定して一件を例外にすると、制限だけの編集は199件の違反を示した。制限の保存と `enforce_call_scope` を同時に送ると、Kernel が確定済みの委譲を読み、残り199件の呼び出しを変換した。二つの構造編集を一回の615バイトの要求で送り、保存42例が合格した。例外一件と別モジュールの53件も維持し、旧入口・呼び出し元・新しい型を使う入口を合わせた10,626件が独立試験で一致した。 [修復の測定](../measurements/qoi/qoi-scope-repair.json)

別の試験では、二つの古い呼び出しが入った作業版を保持し、一回の再開操作で修復した。旧入口の委譲契約を解除した場合は修復を拒否した。承認された意味を明確に復元できる範囲に処理を限定できる。Rust・C++ の参照照会と一括編集でも対応できる類型であり、対照と同条件のエージェントによる復旧費用は未計測。 [再開と修復の前提](../../benchmarks/migration/test_call_scope.py)

### 並行開発で追加された呼び出しを統合する

片側で画像情報をまとめる `ImageSpec` への移行方針を確定し、もう一方で旧入口を使う利用側を独立に2件または200件追加した。Mizume は Git の統合中に保存済みの委譲を適用し、保持例42件を検証した。Rust・C++ は通常の Git で統合できた。未移行のままではコンパイラの非推奨エラーで止まり、言語サーバーが特定した同一関数の参照だけに既存の一括変換を行うと両方式とも通った。例外にした旧利用側、対象外モジュール、同名の別関数は三方式とも保持した。

200件の条件では、各方式の移行後の利用側、旧 C 入口、新しい型付き入口のそれぞれで、公式 QOI から得た2,898個のヘッダーバイトと一致した。Mizume の検証込みの統合は0.93秒。索引を新規に作るところからの照会は Rust が11.24秒、C++ が0.05秒だった。同じ索引を使った三回の照会の中央値はそれぞれ約7ミリ秒、1ミリ秒で、変換は各1ミリ秒未満。時間は一つのローカル校正で、Rust・C++ は統合・照会・変換・ネイティブ検証を別々に実行した。ソース側でも自動化したため、200件の手修正を省いた数を Mizume 固有の利益には数えない。事前作成した変換が対応しない実プロジェクトの呼び出しや、方針の再設定なしに検証まで一貫して適用できる範囲が次の比較対象になる。 [実行記録](../measurements/qoi/qoi-branch-migration.json)・[Git 統合の条件](../BRANCH_MERGE.md#後から加わった呼び出しに移行方針を適用する)

## 再現

macOS arm64 で固定コミットを含む QOI のローカルリポジトリを使う。対照を実行するには rust-analyzer と clangd のパスを指定する。Mizume だけの試験では二つのオプションを省略できる。

```sh
cargo build --release --locked
python3 -m benchmarks.compatibility.qoi.qoi_parameter_migration /path/to/qoi \
  --rust-analyzer /path/to/rust-analyzer --clangd /usr/bin/clangd
python3 -m benchmarks.compatibility.qoi.qoi_parameter_migration /path/to/qoi --sizes 200 --scope \
  --rust-analyzer /path/to/rust-analyzer --clangd /usr/bin/clangd
python3 -m benchmarks.compatibility.qoi.qoi_parameter_migration /path/to/qoi --sizes 200 --scope --match-fields-by-name
python3 -m benchmarks.compatibility.qoi.qoi_scope_repair /path/to/qoi
python3 -m benchmarks.compatibility.qoi.qoi_branch_migration /path/to/qoi \
  --rust-analyzer /path/to/rust-analyzer --clangd /usr/bin/clangd
```
