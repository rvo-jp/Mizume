# simdutf の互換 API が返す観測
<!-- authority: unknown -->

simdutf v9.0.0 は Base64 の詳細デコード API を追加し、v9.2.0 は容量を制限する UTF 変換にも詳細 API を追加した。引き続き利用できる既存 API と、同じ処理について消費入力・出力・終了理由を返す新 API の両方を検査した。 [v9.0.0](https://github.com/simdutf/simdutf/releases/tag/v9.0.0)・[v9.2.0](https://github.com/simdutf/simdutf/releases/tag/v9.2.0)

## 旧 API と詳細 API の照合

v8.2.0、v9.0.0、v9.1.0、v9.2.0 の公開コミットを macOS arm64 でビルドした。Base64 は ASCII の空白やパディングを含む 18 入力を、異なる末尾処理・アルファベットの 4 設定と 8・16 ビットの入力表現で実行した。UTF-16 は正常な入力と対応しないサロゲートを含む 8 入力を、出力容量 0–12 バイトで実行した。各境界で C++ ヘッダーから利用側を再ビルドし、旧 API の終了情報と返された有効な出力バイト列を比較した。

| API | 各版での旧例 | 版の間で異なった旧例 | 詳細結果から旧結果へ写したときの不一致 |
| --- | ---: | ---: | ---: |
| Base64 | 144 | 0 | 0（v9.0.0 以降の各版） |
| UTF-16 → UTF-8 | 104 | 0 | 0（v9.2.0） |

二つの API は異なる規則で旧結果を返す。Base64 の旧カウントは、成功時は出力バイト数、失敗時は入力位置に対応する。UTF 変換の旧戻り値は、出力容量が足りない場合も書いたバイト数を返し、サロゲートの異常を検出した場合は 0 を返す。詳細 API の同じフィールドを選ぶだけでは両方を表現できない。既存の C++ テストも一部の入力でこの対応を確認しており、v9.2.0 で `base64_tests` と `convert_utf16_to_utf8_safe_tests` をビルドして実行したところ、両方が合格した。 [Base64 の結果型](https://github.com/simdutf/simdutf/blob/v9.0.0/include/simdutf/error.h)・[UTF 変換の宣言](https://github.com/simdutf/simdutf/blob/v9.2.0/include/simdutf/implementation.h)・[変換の試験](https://github.com/simdutf/simdutf/blob/v9.2.0/tests/convert_utf16_to_utf8_safe_tests.cpp)

## 旧結果だけで判別できない差

- Base64 を部分入力で止める設定にした `QWJy YQ` では、詳細 API は入力 4 文字の消費と `Abr` の出力を返した。消費数を 7 に置き換えても、旧 API に対応する成功・出力長・バイト列は同じになる。
- UTF 変換では、完了（空入力）、容量不足、サロゲートの異常がいずれも旧 API で 0 になった。異常が先頭で見つかった入力について詳細結果の理由だけを容量不足に置き換えても、旧結果は 0 のままになる。
- UTF 変換が `A` を出力して次の位置でサロゲートの異常を検出した例では、出力した接頭辞を `B` に置き換えても、旧 API が公開する結果は変わらない。

上の置き換えは採点を校正するために観測値に施した。実際の公開版の差として観測したものではない。詳細 API の目的には、終了理由、入力位置、書き込み量、バイト列それぞれの契約が要る。旧利用側が生きていることを確認する比較と、詳細 API が追加の契約を満たすことを確認する比較を併用する。 [各版の観測と三つの反例](../measurements/simdutf/simdutf-observations.json)

## Mizume での再現と対照

UTF-16LE → UTF-8 のスカラー版を、旧来の件数だけを返す形で構造操作から構築した。v9.1.0 の旧 API から取得した 104 件の合格を確認し、原因・消費コード単位数・出力バイト数を詳細 API に公開した。レコード型とフィールドを宣言する 5 編集の後、1 回の `expose_return_details` で既存の値をフィールドに割り当てた。Kernel が本体の移動と旧ラッパーの生成、委譲契約の保存、旧例の再検証を行った。v9.2.0 から追加した 104 件を含む 208 件が合格した。試験用 C ABI 利用側でも、移行前後の 104 件の旧戻り値と容量境界、旧 API が報告する 87 件の書き込みを確認した。対象はこのスカラー変換と試験用 C ABI。上流の SIMD 実装、全 API、既存バイナリとの互換性は未評価。 [採点器](../../benchmarks/compatibility/simdutf/simdutf_compatibility.py)・[実測結果](../measurements/simdutf/simdutf-compatibility.json)

サロゲート異常時に消費数だけを 1 増やす変更を入れた。3 方式とも旧結果の回帰は 0 件で、同じ 17 件の詳細例が差を検出した。Mizume は `verify:true` の確定を拒否し、検査を外して確定させた作業版も `review` で同じ 17 件を基準版からの回帰と判定した。C++ は公開 simdutf の結果、Rust は標準の `decode_utf16` と `encode_utf8` を使う対照で、両方に同じ詳細観測を与えた。試験の準備・実行を通じて選んだ判断と工数は未計測で、回帰検出数に差が生まれるという仮説はこの例では支持されなかった。 [採点データ](../measurements/simdutf/simdutf-compatibility.json)・[Rust の対照](../../benchmarks/provenance/simdutf_std.rs)

旧契約は異常時に書き込み先の内容を規定しないので、その場合は同じバッファを渡して戻り値だけを確認した。Mizume が自動で公開した詳細値は、基準版が既に計算していた。新たな診断や観測を加える場合は、どの値を計算すべきかを決める工程が残る。対照で同じ API 移行を行う費用と、複数の変更を通じて契約を維持する費用は未計測。 [出力条件の保存](../PROTOCOL.md#戻り値と出力バッファを同時に検査する)・[変更レビューの評価](../EVALUATION.md#変更レビューの評価)

### 保持例から詳細値を観測する

確定済みのスカラー変換が既に計算していた三つの値に対し、Kernel が旧例の 104 入力を再利用し、詳細レコードの保持例を生成した。旧 API の戻り値と保存済みの出力チェックに照らして観測し、詳細用のフィールド全体と旧出力条件を保存する。比較手順でも `derive_example` で各旧入力を ID 参照し、新しい期待値だけを個別に渡した。同じ範囲の条件を作る編集は 110 件から 6 件、MCP 要求は 2 回・30,208 バイトから 1 回・1,046 バイトになった。旧版を構築する費用、モデルの入出力トークン、Rust・C++ の API 移行費用はこの差に含まれない。 [再実測](../measurements/simdutf/simdutf-observation-migration.json)・[操作仕様](../PROTOCOL.md#旧-api-を保って詳細結果を公開する)

どちらの手順も、公開 simdutf v9.2.0 から独立に得た詳細値 104 件と一致し、旧条件を合わせた 208 件のうち、消費量だけを誤らせた変更を同じ 17 件で検出した。保存済みの出力チェックを引き継いだのは 87 件。旧契約に出力チェックのない 17 件のバイト列は、新 API の契約として追加する場合に独立した期待値が要る。

消費量と出力量に割り当てる同じ型の束縛を入れ替えると、旧関数は 104 件に合格し、観測した詳細 104 件も自身の結果とは整合した。一方、上流 v9.2.0 に対する独立採点では 40 件が不一致だった。Kernel が再利用できるのは確定版が計算した値と旧条件で、フィールドの意味の選択を照合するには新 API の要求や独立した基準が必要になる。

## 外部ビルドで simdutf を差し替える

同じ Mizume オブジェクトを、実際にビルドした v9.1.0 と v9.2.0 の静的ライブラリに別々にリンクした。C++ の薄いアダプターは UTF-16LE のバイト列を上流 API のコード単位へ変換する。旧 API の外部利用側は各版で 104 件のカウントと容量境界、87 件の書き込みに合格した。SPG とオブジェクトは二つのリンクで同一。 [リンクの再現](../../benchmarks/compatibility/simdutf/simdutf_native_link.py)・[アーカイブと試験の記録](../measurements/simdutf/simdutf-native-link.json)

同じ SPG に詳細入口を追加して v9.2.0 をリンクすると、旧宣言を保ち、旧例と詳細例に各 104 件合格した。詳細例は理由、消費コード単位数、出力数、出力バイトと容量の境界を照合した。詳細値は C アダプターが別の出力バッファへ書く。 [外部 C 呼び出し](../DESIGN.md#外部-c-関数をオブジェクトから呼び出す)

旧版と詳細版のアダプターは、SPG のインポート宣言から生成したヘッダーを読み込んでビルドした。同じ方式による小規模試験では、出力バイト列を扱うアダプターを C17 と C++17 で別々にリンクして実行し、マスク引数だけを符号付きに変えた定義を C コンパイラが拒否した。 [ヘッダーの仕様](../PROTOCOL.md#c-および-c-向けヘッダーを生成する)・[型の不一致を検出した試験](../../benchmarks/native/test_byte_view.py)

それぞれのリリースを別々のアーカイブとして SHA-256 で固定した検証も行った。旧 API が参照する `archive` の値だけを切り替え、Kernel の `review` が各版のアーカイブをリンクし直した。104 件の旧例は両方で合格した。詳細入口を追加する編集では、C 公開宣言に結び付けた 208 件を動的ライブラリに対して確定前に検査した。外部の新旧クライアントでも同じ動作を確認した。アーカイブの内容が変わった場合は検証を止める。移行や開発コストの差、実行性能は未測定。 [版を固定する設定](../PROTOCOL.md#外部アーカイブの版を固定する)・[両版の観測](../measurements/simdutf/simdutf-native-link.json)

詳細版の `deliver` に承認済み Git コミットを指定し、旧 104 例を両版で確認してから発行した。208 件の新旧条件に合格した動的ライブラリをそのまま利用側に渡した。別の小規模試験では、C の実行例がロードしたファイルと、発行先のファイルで inode が一致した。 [発行の測定](../measurements/simdutf/simdutf-native-link.json)・[同一ファイルの試験](../../benchmarks/native/test_native_archive.py)

候補での旧 104 例が現在の条件と一致するため、その発行操作で既に得た合格を使い、候補で同じ入口をもう一度呼ぶ処理を省いた。同じ開始版・編集・出力名で新旧の Mizume を交互に 5 回ずつ起動すると、`deliver` の中央値は 5.469 秒から 4.102 秒になった。応答、確定した SPG、発行したライブラリのバイト列は各回で一致した。旧例の出力条件だけを書き換えた別試験では、発行予定の候補で旧条件を改めて実行し、発行を拒否した。 [発行時間の記録](../measurements/simdutf/simdutf-native-link.json)・[旧条件を変えた試験](../../benchmarks/native/test_native_archive.py)

Kernel が発行する動的ライブラリの公開シンボルを `nm` で確認したところ、`convert_prefix` と `convert_details` の 2 件だった。別の小規模な静的依存では、公開範囲を指定する前の生成物に、SPG の公開宣言に加えて依存側の 2 シンボルも含まれていた。公開範囲を宣言から指定すると、依存を呼び出す挙動を保ったまま公開名を限定できた。 [公開範囲の決定](../DESIGN.md#c-から呼べる動的ライブラリ)・[固定アーカイブのテスト](../../benchmarks/native/test_native_archive.py)

ファイル変換 CLI では、Mizume の構造操作から入力ファイルと出力バッファを作り、固定した simdutf に範囲を渡した。書き込んだ長さで結果を切り詰めて保存する。外部の実装が容量を超える長さを報告しても保存へ進まない。v9.1.0 と v9.2.0 でそれぞれ 104 件の出力ファイルを照合してから `deliver` で発行した。v9.2.0 の発行前には、承認済みの v9.1.0 の Git コミットを `preserve_from` に指定し、旧例を両版で実行して 104 件すべてが合格した。発行済みの二つの実行ファイルを別の入力ファイルから実行して結果を確認した。 [CLI の再現と検査](../../benchmarks/compatibility/simdutf/simdutf_native_link.py)・[結果](../measurements/simdutf/simdutf-native-link.json)

### 同じハッシュでアーカイブを再ビルドする

同じ macOS arm64 とビルドツールを使い、各上流コミットを二つの独立した絶対パスへ展開してビルドした。片方は空白を含むパス。上流の静的ライブラリと通常のアダプター結合では両版ともハッシュが異なった。結合を Apple の `libtool -static -D` で行うと、両版とも別の作業場所で同じバイト列を再現できた。再ビルドの SHA-256 は、Kernel で合格したアーカイブの版指定と一致する。すでに同じファイルがあれば再利用し、期待する名前に異なる内容がある場合は置き換えずに止まる。SDK やコンパイラの版が異なる場合の一致は未検証。 [Apple のアーカイブ実装](https://github.com/apple-oss-distributions/cctools/blob/main/misc/libtool.c)・[ツール版と再ビルド記録](../measurements/simdutf/simdutf-native-link.json)

Mizume のプロジェクトで使用するアーカイブを再構築する場合は、版指定に使った SHA-256 を出力と照合し、発行側の環境変数を設定する。

```sh
python3 -m benchmarks.compatibility.simdutf.simdutf_native_link /path/to/simdutf --prepare-archives "$PWD/authorized-archives"
export MIZUME_NATIVE_ARCHIVES="$PWD/authorized-archives"
```

## 機能構成を変えながら公開契約を保持する

v9.3.3、v9.4.0、v9.5.0 を同じ C++17 設定でビルドした。各版で Base64 だけを無効にすると、公開ヘッダーに宣言がある UTF-8 のコードポイント数と UTF-16 のコード単位数の C シンボルもリンクできなくなった。C API を使う C++ と Rust は、各3版で同じリンク失敗を検出した。C++ API を直接呼ぶ対照は全6構成で、NUL、補助平面の文字、64バイト前後の入力を含む26件に合格した。C インターフェースの実装は複数の機能をまとめて条件にしている。 [上流の ABI 条件](https://github.com/simdutf/simdutf/blob/v9.4.0/README.md#abi-compatibility)・[C インターフェースのビルド条件](https://github.com/simdutf/simdutf/blob/v9.5.0/src/simdutf_c.cpp)

同じ公開 C 入口を持つ製品を、標準構成の v9.3.3、縮小構成の v9.4.0、標準構成の v9.5.0 の順で発行した。縮小構成では C++ API を呼ぶ二つの薄いアダプターを作り、Mizume の公開入口と保持例の ID を維持した。未適応のアーカイブに差し替える候補は `missing_native_symbol`、同じ型を持つ二つのカウントの呼び出し先を取り違えた候補は `unproven_native_export_result` で拒否した。最後の版では二つの既存入口を維持し、Base64 出力長の公開入口と11件の保持例を追加した。

候補を再検証して発行する方式と、ホストが許した静的アーカイブの事前検証結果を引き継ぐ方式を、順序を交互に各5回実行した。発行応答、確定 SPG、各成果物のバイト列は両方式で一致した。別のロードで各成果物の全条件を再確認した。 [計測と6構成のリンク結果](../measurements/simdutf/simdutf-profile-release/results.json)

| 発行先 | 保存例 | 承認から発行までの中央値、再検証 | 同じ事前検証を引き継ぐ |
| --- | ---: | ---: | ---: |
| v9.3.3 | 26 | 740 ms | 3 ms |
| v9.4.0、Base64 無効 | 26 | 1,460 ms | 10 ms |
| v9.5.0 | 37 | 1,500 ms | 12 ms |

この測定は同じ Mizume の二つの発行経路を比較し、アダプターの設計や承認条件の準備は計時範囲から外している。Rust と C++ の発行工程でも、検査した成果物のバイト列を保持して発行できる。次の比較では、変更された公開入口を見つけて適切なアダプターへ接続し、利用側の契約を繰り返し検証するまでの作業を数える。

### 発行方針から接続先を適用する

縮小構成への移行で、ホストは新しいアーカイブのハッシュと、各公開入口が呼ぶアダプターを `native_headers.return_from` に登録している。試作した Kernel はこの方針を読み、既存の呼び出しと戻り値を辿って公開名とノード ID を維持した。同じインポートを共有する未承認の公開入口がある場合は、変更を拒否した。二つの Mizume 経路を各3回比較し、試作固有の報告項目と構造編集内の挿入位置を除き、確定 SPG、成果物、発行応答が一致した。

| 発行先 | 通常の構造編集数 | 自動適用の構造編集数 | 事前検証の要求、通常 → 自動適用 | 独立した利用側の検査 |
| --- | ---: | ---: | ---: | ---: |
| v9.3.3 | 0 | 0 | 91 → 118バイト | 26件 |
| v9.4.0、Base64 無効 | 3 | 0 | 583 → 118バイト | 26件 |
| v9.5.0 | 20 | 19 | 3,076 → 2,953バイト | 37件 |

Rust と C++ でも、同じ承認表と既知の二種類の署名から公開ラッパーを生成した。全3版でソースの個別編集が0件で、同じ利用側の検査に全件合格した。アダプターの作成、対応の承認、生成器と試験の用意は共通の前提。v9.5.0 の Mizume の編集には追加の保持例の登録も含まれる。対照は保持例を採点器から読み込むため、この編成から総編集費は推定できない。直接転送に限れば、約240行の Kernel の変更を本体に取り込む根拠にはならない。既存の本体が複数の呼び出し元に共有され、承認表から生成したラッパーだけでは利用側の振る舞いを維持できない案件を次の対象にする。 [試験数と要求サイズ](../measurements/simdutf/simdutf-provider-adoption/results.json)

試作の再現はローカルの `research/simdutf-provider-adoption`（`920944d`）を別の作業ツリーに展開してビルドし、下記の構成比較を `--repetitions 3` で行う。要求サイズには MCP のツール引数のみを数えた。

### 観測と利用側の試験を再現する

```sh
python3 benchmarks/provenance/simdutf_observations.py /path/to/simdutf
cargo build --release --locked
python3 -m benchmarks.compatibility.simdutf.simdutf_compatibility /path/to/simdutf
python3 -m benchmarks.compatibility.simdutf.simdutf_compatibility /path/to/simdutf --compare-observed-migration
python3 -m benchmarks.compatibility.simdutf.simdutf_native_link /path/to/simdutf
python3 -m benchmarks.compatibility.simdutf.simdutf_profile_release /path/to/simdutf
```

観測の再現には指定する Git リポジトリに 4 リリース、3 方式の比較と外部リンクには v9.1.0 と v9.2.0 のコミットが必要。ビルドと利用側の実行は一時ディレクトリで行う。

機能構成の比較には v9.3.3、v9.4.0、v9.5.0 のコミット、CMake、Clang、Rust、macOS の `libtool` を使う。

発行時間を比較する場合は、`--compare-c-replay /path/to/previous/mizume` で、旧 C 例を候補で再実行する `f554cb6` の実行ファイルを指定する。
