# 承認した出力条件の検証

実装の旧版との互換性に加え、製品が要求する戻り値の範囲や入出力の関係も検査する。Mizume では、独立して承認した条件を SPG 上の真偽値関数で表す。条件関数は対象関数の引数を順に取り、最後の引数として実際の戻り値を受け取る。Kernel は対象と承認済みの条件を合成し、条件が偽になる入力の有無を全入力について調べる。 [Dafny の事後条件](https://dafny.org/dafny/OnlineTutorial/guide.html#pre--and-postconditions)・[Kani の関数契約](https://model-checking.github.io/kani/reference/experimental/contracts.html)

条件は選択した Git コミットの SPG にある公開関数から取得する。作業版の同名の関数が変わっても、選択した承認内容を使う。元の実装が存在しない新規 API にも適用できる。小さな統合試験では、結果が 0〜9 である条件に対して 3 を返す版と 7 を返す版が合格し、10 を返す版は具体的な反例を返した。 [操作と対象範囲](../AGENT_INTEGRATION.md#変更範囲と検証状況を確認する)・[統合試験](../../benchmarks/compatibility/test_postcondition.py)

## QOI の出力条件

差分デコードで、各色成分が 0〜255 の範囲にあり、透明度が前の画素と同じである条件を作った。正常な実装は両方を満たした。赤と透明度の取り違えを入れた版は保存例 8 件を通り、同じ故障を含む旧版との全入力比較でも一致した。作業版の条件関数を常に真に変更しても、承認した Git 版の条件を指定した検査は反例を見つけた。その入力で実際の上流 C デコーダーは透明度 10、故障を含む Mizume の C 入口は 255 を返した。 [試行記録](../measurements/qoi/qoi-postcondition.json)・[比較した上流の処理](https://github.com/phoboslab/qoi/blob/ffb2d2cb74a1de60819b21b939f7209aa53e91c1/qoi.h#L561)

QOI の差分デコードの比較式では、算術正規化と SMT の構成は 1 秒で判断できず、固定長ビットベクトル向けの処理では約 0.03 秒で反例が存在しないと判定した。透明度で互換性の範囲を分ける次の試験では、逆に固定長ビットベクトル向けの処理が 1 秒で時間切れとなり、同じ式を SMT に渡すと約 0.03 秒で反例を得た。出力条件では先に SMT を 200 ms まで試し、必要に応じて固定長ビットベクトル向けの探索へ切り替える。各ソルバー実行は1秒を上限とする。未判定の場合は、式を簡略化してビット展開する戦略で一度再試行する。反例は対象と条件を別々にネイティブ実行して確認する。

C++ の CBMC と Rust の Kani でも同じ出力条件をハーネスに記述し、正常な版を受理して故障版を拒否できた。条件が自然言語の要求を十分に表すかは、独立した期待値とレビューで確かめる。承認した出力条件を保持要求にすると、発行、統合、履歴修復の確定前にも適用できる。故障を含む QOI の発行を再試行し、保持条件が反例を返して成果物の公開を止めることを確認した。同等の条件を使ったときの三方式の準備・維持費用は今後の比較対象になる。 [対照の実行記録](../measurements/qoi/qoi-postcondition-controls.json)

## 承認した入力だけで結果の変更を許す

QOI の色索引を使う下流の課題で、透明度が 0 の入力だけを不透明として扱う変更を承認した。ほかの全入力については元の色索引との一致を要求した。元の実装と透明度の条件を保存した版から Kernel が事後条件を生成し、発行計画にその承認版を固定した。例外内の新しい振る舞いには保持例を追加した。 [構造操作](../PROTOCOL.md#互換性を維持する入力の範囲を組み立てる)

同じ条件を手組みした経路と生成した経路で、256件の C 利用側の結果を固定版の上流と照合した。64件が承認どおり変わり、そのほかは一致した。透明度 1 にも変更を広げ、作業版の例外判定を常に真にする対照では、両経路とも保持した条件が反例を返し、確定済み SPG と発行先を保持した。承認した条件を組み立てる操作配列は、手組みの21編集・1,408バイトから1編集・101バイトになった。この計測範囲には例外の選択、承認、発行、およびエージェントの利用コストは含まれない。レコードの試験では名前で識別した二つの `i32` フィールドの取り違えも検出した。 [発行と外部照合の記録](../measurements/qoi/qoi-scoped-approval.json)・[レコードの回帰試験](../../benchmarks/compatibility/test_postcondition.py)

## PNG の同点規則から実装を選ぶ

Paeth 予測は、左・上・左上の値に対して距離を求め、同点の場合は左、上、左上の順に選ぶ。この規則を承認してから、新しい公開関数の Hole と候補となる実装二つを作った。どちらも保存例を通るが、上と左上が同点のときに優先順位を守るのは一方だけ。 [PNG 第三版の Paeth 予測](https://www.w3.org/TR/png/#filter-type-4-paeth)

保存例だけを使う `complete_call` は二つの候補を返した。承認した条件を加えると、Kernel は二つを照合し、違反した方を除いた。残る候補で保存例を実行し、一つの発行要求で動的ライブラリを生成した。4,096個のグレースケール PNG を libpng 1.6.49 で実際にデコードし、選ばれた実装の結果がすべて一致した。除外した候補を単独でビルドすると16件が違った。たとえば左・上・左上が `(0, 3, 1)` のとき、libpng は3、除外した方は1を返した。 [3回の実測](../measurements/png/png-paeth-selection.json)

発行要求の引数は141バイト、発行までの中央値は2.820秒だった。承認版には距離計算の補助関数などを含む111ノードがあり、条件の構築はこの発行時間に含まれない。条件だけで選べる場合、複数の候補が条件を満たす場合、ソルバーが使えない場合は統合試験で確認した。 [呼び出し構築の試験](../../benchmarks/compatibility/test_postcondition_synthesis.py)

同じ二つの候補と条件を C++ と Rust でも用意した。CBMC と Kani は正しい方をそれぞれ受理し、同点で誤る方を拒否した。両方式とも、ビルドした正しい候補は libpng の4,096件と一致し、故障版は同じ16件で違った。対照では条件ハーネスと候補の実行をスクリプトで組み合わせた。Mizume では、保存した承認条件を新しい API の確定と発行にそのまま使った。比較には今後、条件と連携手段の準備費用も含める。 [C++ と Rust の対照結果](../measurements/png/png-paeth-controls.json)

## 候補を区別する入力を求める

上と左上が同点の場合の事後条件を登録せず、同じ Paeth の保存例で二候補が残る状態を検証した。Kernel は戻り値が異なる入力を求め、両候補をネイティブ実行して結果を確認した。入力の下位8ビットは `(117, 150, 128)` で、結果は150と128に分かれた。両候補は入力を8ビットに正規化するため、この組で libpng を実行し、150を受け入れ条件にした。到達不能な戻り値を送る試験では、条件も成果物も保存されなかった。

回答後、保持例の追加と候補の確定・発行を一度の要求で実行した。条件を追加してから別の要求で確定する経路も、同じ回答を与えて動作を照合した。両経路を含む3回の試行では、回答後のツール呼び出しは2回から1回、当初の照会を含む引数は439バイトから415バイトになった。候補を区別する応答は中央値2.014秒、回答から発行までは1.921秒。発行した実装は libpng との4,096件の独立比較に合格した。この経路では一入力に対する期待値を確定しており、全入力の条件は上の試験で扱った。 [実行記録](../measurements/png/png-paeth-decision.json)・[判断を反映する操作](../PROTOCOL.md#保存した条件から呼び出し先を選ぶ)

### 四候補を二つの質問で選ぶ

PNG の左と左上、上と左上が同点になったときの優先順位を独立に変えた4候補を用意した。最初の4例には全候補が合格した。旧処理系 `f8e2617` は候補4件を返し、候補を区別する入力は出なかった。更新版は、同じ戻り値に集まる候補が少なくなる入力を求め、全候補のネイティブ結果を再確認した。最初の入力で候補を2件ずつに分け、libpng による回答の後、次の入力で1件を選べた。二つの回答を保存して発行した公開関数は、libpng 1.6.49 がデコードした4,096件と一致した。 [入力と各候補の結果](../measurements/png/png-paeth-candidates.json)

同じ4方式を独立した C コードにし、256³ 通りの入力を調べた。どの入力でも戻り値は最大2種類だった。この対照では、戻り値を一つ答える質問だけで4方式を区別することはできない。C の列挙は約0.10秒で、Mizume の質問は候補の試験を含めて約2.7秒と3.0秒だった。C 側では8ビットの探索範囲と専用ハーネスを用意した。Mizume は同じ SPG 操作から探索条件とネイティブ照合を生成した。候補が全入力で同じ戻り値を持つ試験では、同値を報告して実装の選択を保留した。

```sh
python3 -m benchmarks.compatibility.png.png_paeth_candidates --z3 /path/to/z3 \
  --before /path/to/mizume-at-f8e2617
```

## 再現

固定版の QOI と Z3 を用意する。PNG の比較では `pkg-config` で選べる libpng を使用し、実際にロードした版の番号を照合する。 [QOI とソルバーの環境](SCALAR_COMPATIBILITY.md#再現)

```sh
cargo build --release --locked
python3 -m benchmarks.compatibility.qoi.qoi_postcondition /path/to/qoi --z3 /path/to/z3
python3 -m benchmarks.compatibility.qoi.qoi_scoped_approval /path/to/qoi --z3 /path/to/z3
python3 -m benchmarks.compatibility.qoi.qoi_postcondition_controls --cbmc /path/to/cbmc --kani /path/to/kani-driver
python3 -m benchmarks.compatibility.png.png_paeth_selection --z3 /path/to/z3
python3 -m benchmarks.compatibility.png.png_paeth_decision --z3 /path/to/z3
python3 -m benchmarks.compatibility.png.png_paeth_controls --cbmc /path/to/cbmc --kani /path/to/kani-driver
```

## 保存例を通る故障を同じ関数内で復旧する

承認した Paeth の実装について、上と左上の優先順位を決める比較を変更し、同時に勾配の加算順序を入れ替えた。従来の四つの libpng 例はすべて通った。別に用意した4,096個のグレースケール画像では誤った版の16件に差があり、正規化した全16,777,216組でも21,590件に差があった。

保持した戻り値の同値条件は実行例を通る故障を検出した。Mizume の `recover` は比較演算のノード一つを戻し、同じ関数内の加算順序と C 宣言を保った。八つの実行条件と全入力の証明を再確認し、再発行した C 入口は libpng の4,096件と全列挙に一致した。アフィン式だけを復旧する比較処理系は、この分岐を含む関数で復旧を保留した。二つの修復が同値になる対照と、一つの修復が別の保持例に矛盾する対照では、どちらも作業版を確定しなかった。 [Mizume の復旧結果](../measurements/png/png-paeth-recovery.json)

Rust と C++ には同じ承認済み実装と、正規化した全入力で判定する C ハーネスを用意した。Git の二つの差分を一つずつ戻してコンパイルすると、両方式で誤った比較だけを戻す変更が選ばれ、加算順序は維持された。各方式とも libpng の4,096件に合格した。この関数では正規化した全入力を列挙でき、差分の選択・ビルド・列挙に約1.0～1.1秒かかった。Mizume の復旧操作は、旧版の取得・証明・実行条件・SPG の確定まで約2.3秒だった。測定は一回ずつで、検証手順を準備してからの所要時間を記録した。採用判断には、手順の準備と維持を含む複数回の保守と、列挙できない入力範囲が必要になる。 [Rust と C++ の対照結果](../measurements/png/png-paeth-recovery-controls.json)

```sh
cargo build --release --locked
MIZUME_Z3=/path/to/z3 python3 -m benchmarks.compatibility.png.png_paeth_recovery
python3 -m benchmarks.compatibility.png.png_paeth_recovery_controls
```

### 共有関数の故障を200件の公開入口から取り除く

Paeth を使う公開関数を同じモジュールに200件追加し、既存の Paeth 単体と利用側のモジュールに、同じ承認版を参照する保持条件を一つずつ付けた。比較演算の誤りは200件すべてに波及した。先行処理系は4件の利用側でも複数の証明失敗を返した。更新版は直接の条件から Paeth の復旧箇所を選び、二つの保持条件と八つの保存例を再確認して一度の `recover` で確定した。200件の公開 C 入口は、libpng に基づく各5件、計1,000件で一致した。別の入口にも独立した故障を加えると、その入口の証明が失敗して確定を拒否した。 [4件の比較](../measurements/png/png-paeth-dependent-small.json)・[200件の復旧](../measurements/png/png-paeth-dependent-200.json)

Rust と C++ にも同じ200件の入口を追加した。各方式とも、共有関数を全入力で検査し、各入口を同じ1,000件で採点すると、正しい修復を選び、別の入口に残った故障を検出した。この比較の入口は同じ処理を利用する生成コード。Mizume の発行条件は公開関数すべての戻り値を全入力で検証する。対照では共有関数に全入力検査、各公開入口に保存例を使った。エージェントの探索・レビュー費用と、異なる更新を含む実プロジェクトでの繰り返しは今後の比較対象にする。 [200件の対照](../measurements/png/png-paeth-dependent-source-controls.json)

GNU/Linux aarch64 でも同じ手順を実行した。Debian 13 の libpng 1.6.48 では二つの質問で4候補を1件に絞り、独立した4,096件に合格した。共有関数の復旧では、三方式とも200件の C 入口の1,000件に合格し、別の入口の故障も検出した。 [Linux の候補選択](../measurements/png/png-paeth-linux-candidates.json)・[Linux の局所復旧](../measurements/png/png-paeth-linux-recovery-200.json)・[Linux の Rust・C++ 対照](../measurements/png/png-paeth-linux-controls-200.json)

macOS と GNU/Linux では、Clang、Rust、`pkg-config` から参照できる libpng の開発環境を使う。

```sh
MIZUME_Z3=/path/to/z3 python3 -m benchmarks.compatibility.png.png_paeth_recovery --clients 200
python3 -m benchmarks.compatibility.png.png_paeth_recovery_controls --clients 200
```

#### 反例を探す対象を共有関数に絞る

同じ故障を4件、32件、200件の利用側に波及させ、共有関数の修復に対応する前後の処理系を各一回実行した。各組は同じ承認版、故障スナップショット、Z3 4.15.7 を使う。`recover` が起動した Z3 のプロセスだけを数える。修復後は共有関数に加えて依存モジュールの全条件を検証した。

| 利用側の公開入口 | 以前の Z3 起動回数 | 更新後の Z3 起動回数 | 更新後の復旧時間 |
| ---: | ---: | ---: | ---: |
| 4件 | 10回 | 2回 | 2.12秒 |
| 32件 | 66回 | 2回 | 2.70秒 |
| 200件 | 310回で打ち切り | 2回 | 2.87秒 |

以前の処理系は4件と32件で全体の失敗を報告し、200件では100秒の計測枠を使い切った。いずれもスナップショットを変えなかった。更新後は、直接の条件だけを使って共有関数の故障を特定した。復元後の利用側は同じ計算に帰着したので、全条件を再検証する段階でソルバーの追加起動を要しなかった。利用側に別の故障が残る対照は確定を拒否した。この測定の対象は、Kernel が共通の原因を特定して確定する間の作業。 [比較する処理系・入力・計測](../measurements/png/png-paeth-recovery-solver-profile.json)

比較版は `29238e4` を別の作業場所でビルドして指定する。

```sh
MIZUME_Z3=/path/to/z3 python3 -m benchmarks.compatibility.png.png_paeth_recovery \
  --solver-profile --before /path/to/previous/mizume
```

#### 共有関数に個別の条件を置かずに復旧する

Paeth の計算関数を非公開にし、公開入口を持つモジュールに全入力の戻り値条件を一つ置いた。保持例8件も公開入口に付けた。変更された公開入口の反例から呼び出し関係を辿ると、以前の比較演算に戻す候補だけが条件を満たした。Mizume は比較を復旧し、同時に入った加算順序の変更を保持した。4入口では旧処理系 `de3a226` が修復せず、更新版は約2.09秒で確定した。200入口では約2.56秒で確定し、全入口の計1,000件と `paeth` の正規化した全16,777,216入力で独立の結果に一致した。 [4入口と旧版](../measurements/png/png-paeth-module-recovery-4.json)・[200入口](../measurements/png/png-paeth-module-recovery-200.json)

影響先のいずれかに独立した回帰、承認版に含まれない公開入口、ファイル書き込みのある呼び出し経路がある場合は、スナップショットを変えなかった。同じ公開結果を満たす一箇所の修復が二つある対照と、復旧によって別の保持例に違反する対照も拒否した。

二つのモジュールを別々の Git コミットで承認した統合試験では、一方から他方の公開関数を呼び出しても各承認範囲を維持する修復が成立した。利用側に別の回帰がある場合と、利用側の承認版に存在しない公開関数を追加した場合は確定を拒否した。 [別承認の統合試験](../../benchmarks/review/test_result_proofs.py)

Rust と C++ でも予測処理を非公開にした。同じ二つの Git 差分を一つずつ戻し、公開 `paeth` を全入力で検査した。残りの入口は同じ計算結果に固定の定数を足す生成コードであり、ソースが同一であることと計1,000件を確認した。両対照は修復箇所を特定し、別の入口に加えた独立の故障も検出した。準備済みの対照で探索・ビルド・検査にかかった時間は C++ 約1.36秒、Rust 約1.48秒だった。Mizume は確定までを測っており、計測区間と全入力を検査した入口の範囲が異なる。この課題で確認したのは、個別条件を用意せずに Kernel が修復と検証を行えること。生成した入口と事前に組んだ対照から、エージェントの保守費用や大規模な実プロジェクトでの優位性は判定できない。 [Rust・C++ の対照](../measurements/png/png-paeth-module-recovery-controls-200.json)

```sh
MIZUME_Z3=/path/to/z3 python3 -m benchmarks.compatibility.png.png_paeth_recovery --module-only --clients 200
python3 -m benchmarks.compatibility.png.png_paeth_recovery_controls --module-only --clients 200
```

4入口の比較では、Mizume のコマンドに `--clients 4 --before /path/to/mizume-at-de3a226` を指定する。

独立した二つの回帰では、通常の復旧は他方に残った回帰を検出して確定を見送った。独立した修復を許可した場合は、二箇所を戻してすべての公開結果を照合し、一回の確定で直した。両方の変更を使う公開関数がある対照では、呼び出し元の範囲が重なるため確定を拒否した。 [独立性と原子性の統合試験](../../benchmarks/review/test_result_proofs.py)
