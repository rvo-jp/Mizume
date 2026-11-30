# SDL の受け取り値の有効期間を引き継ぐ
<!-- authority: unknown -->

## 試験前の登録

SDL3 の開発中には、呼び出し側が解放する戻り値を一時値へ変更し、一時値を無効にする時点を変更してから、主に呼び出し側が解放する方式へ戻した。Dear ImGui の SDL3 バックエンドも途中と復帰後に変更した。型と関数名が同じ場合にも、新しい手入れの方針を利用側全体へ引き継げるか調べる。 [公開ヘッダーへの一時値注釈の導入](https://github.com/libsdl-org/SDL/commit/5e513ecc7fed56794f567407b1a7cbe56bc995a3)・[SDL の方針の再変更](https://github.com/libsdl-org/SDL/commit/4f55271571fbaf63fc8c1c0924512628fb6ed970)

| 段階 | SDL の固定コミット | 試験する判断 |
| --- | --- | --- |
| 基準 | [最初の移行の直前](https://github.com/libsdl-org/SDL/tree/3bc81a81f5cc56bf58f02bb78c16d450b6f881d6) | 既存の取得結果の受け取り方 |
| 1 | [イベント処理に関連する一時値](https://github.com/libsdl-org/SDL/commit/5ce0aacaa406869ef83fb9e0ae5c7702ab8b3c44) | 一時値の有効期間を呼び出し側が意識する |
| 2 | [スレッド別の明示的な一時値の解放](https://github.com/libsdl-org/SDL/commit/5e513ecc7fed56794f567407b1a7cbe56bc995a3) | 型を維持したまま有効期間の境界が変わる |
| 3 | [一時値を公開 API から除去](https://github.com/libsdl-org/SDL/commit/4f55271571fbaf63fc8c1c0924512628fb6ed970) | 解放を伴う結果と、引き続き借用する結果を区別する |
| 確認 | [最初の安定版 3.2.0](https://github.com/libsdl-org/SDL/tree/535d80badefc83c5c527ec5748f2a20d6a9310fe) | 公開版での型と注釈を確認する |

主な利用側の境界はクリップボード文字列とゲームパッド ID 配列。両 API の型を Clang の構造情報から確認し、全公開ヘッダーで一時値の注釈を持つ関数を列挙する。Dear ImGui については、実際の四つの改訂における取得箇所、コピー、解放責務の宣言を照合する。今回の範囲はヘッダー・ソース・コンパイル時の確認。端末のクリップボードやデバイスは使わない。

次へ進む条件は、型による検査と SDL の公式移行ツールを対照に入れたうえでも、利用側で何度も選び直す仕事が残ること。C++ の RAII、Rust の借用型と安全なラッパーにも、同じ提供元の注釈・検査・方針を許す。まず適用対象、処理の起点、複数の借用値を同時に無効にする境界を一つの宣言から追跡できる範囲を調べる。途中の SDL 版は正式リリースの連続更新として数えない。

## 実際に変わった契約

macOS arm64 の Apple Clang 21.0.0 が公開ヘッダーから得た二関数の型は、段階 1 と 2 でそれぞれ完全に一致した。イベント処理に結び付いていた一時値の無効化は、段階 2 でスレッドごとの明示的な解放へ変わった。この違いはコンパイルした関数型には現れない。 [段階 1 の有効期間](https://github.com/libsdl-org/SDL/blob/5ce0aacaa406869ef83fb9e0ae5c7702ab8b3c44/docs/README-strings.md)・[段階 2 の解放 API](https://github.com/libsdl-org/SDL/blob/5e513ecc7fed56794f567407b1a7cbe56bc995a3/include/SDL3/SDL_events.h)

| 関数 | 基準・段階 3・安定版 | 段階 1 と 2 |
| --- | --- | --- |
| `SDL_GetClipboardText` | `char *(void)` | `const char *(void)` |
| `SDL_GetGamepads` | `SDL_JoystickID *(int *)` | `const SDL_JoystickID *(int *)` |

段階 2 で一時値の注釈が付く公開関数は81件。このうち71件は、段階 1 との比較で注釈を外した戻り値と引数の宣言が空白を除き同じだった。段階 3 には呼び出し側で解放する注釈が33件あり、うち30件は段階 2 の一時値だった。安定版のヘッダーからはこの注釈マクロ自体が消えた。両マクロは、そのまま Clang に渡すと共通の宣言マクロに展開される。段階 1 と 2 で型が同じという Clang の確認は表の二関数が対象で、71件は宣言の文字列の照合。 [一時値注釈の定義](https://github.com/libsdl-org/SDL/blob/5e513ecc7fed56794f567407b1a7cbe56bc995a3/include/SDL3/SDL_begin_code.h)・[全シンボルと Clang の計測](../measurements/sdl/result-lifetimes/results.json)

Dear ImGui は、借りた文字列を後で使えるようコピーを加え、呼び出し側が所有する版に移るとコピーを外した。ゲームパッドの配列では、呼び出し側の解放を一時値への移行時に外し、所有する版への復帰後に戻した。呼び出し箇所の書き換えと別に、借用値をどこまで使うかという製品側の情報が要る。 [文字列の借用への対応](https://github.com/ocornut/imgui/commit/c2d21ab04f26a9846fc303dae710a57446bbe4d3)・[文字列の所有への復帰](https://github.com/ocornut/imgui/commit/5c9fb8f0648ed8b7be9c8f571157eefbf7ba1c88)・[ゲームパッドの借用への対応](https://github.com/ocornut/imgui/commit/eb72b5a8eeefd41e845dadbb4758e6f341f3f4a9)・[ゲームパッドの所有への復帰](https://github.com/ocornut/imgui/commit/6a7319543c4b0bfdf3b6b06ce8a14d762aba985e)

同じ型を持つ版を区別するには、提供元の有効期間の規則を保持する必要がある。さらに利用側の使い方から、値をその場で使う、後へ渡すためにコピーする、受け取った所有値を解放する、という選択を導く余地がある。Mizume では、宣言した無効化が有効な外部資源と重なると、間に別の関数を挟んでも確定を拒否できる。模擬アーカイブでは直接・二段の間接呼び出しを拒否して保存版を保持し、範囲を閉じてからの呼び出しを実行できた。資源を無効にする条件の自動取得、スレッド独立性、コピーの選択と費用の評価は未検証。SDL の移行スクリプトと、同じ注釈を使う Rust・C++ の対照で、更新ごとにどの判断が残るかを確認する。 [SDL の公式移行ガイド](https://github.com/libsdl-org/SDL/blob/release-3.2.0/docs/README-migration.md)・[現行の外部資源](../PROTOCOL.md#c-の資源を範囲内で使う)

## 保存された規則と型検査の対照

`SDL_GetBasePath` は五つの固定版で同じ Clang の関数型を持ち、共通 C 実装もバイト単位で一致した。段階 2 だけヘッダーに一時値の注釈が付いている。共通実装はキャッシュしたポインタを返す。公開仕様からいえる有効期間を使い、その実装の観察だけから借用を延ばさない。提供元は同じ注釈の下で実装を変更できる。 [段階 2 のヘッダー](https://github.com/libsdl-org/SDL/blob/5e513ecc7fed56794f567407b1a7cbe56bc995a3/include/SDL3/SDL_filesystem.h)・[段階 2 の共通実装](https://github.com/libsdl-org/SDL/blob/5e513ecc7fed56794f567407b1a7cbe56bc995a3/src/filesystem/SDL_filesystem.c)

型検査の校正では外部処理を模した関数と、その二段の呼び出しを使った。以前の契約では三つの呼び出し配置がすべて通る。変更後は資源が開いている直接・間接呼び出しを拒否し、閉じたあとの間接呼び出しを受理することを確認した。診断と受理結果は Apple Clang 21.0.0 と Rust 1.96.1 で記録した。校正コードはコンパイルだけを行う。 [C++ の能力注釈](https://clang.llvm.org/docs/ThreadSafetyAnalysis.html)・[Rust の借用](https://doc.rust-lang.org/book/ch04-02-references-and-borrowing.html)・[全試行と診断](../measurements/sdl/result-lifetimes/results.json)

| 対照 | 提供元の変更を反映した直後 | 二段の呼び出し側へ反映した後 |
| --- | --- | --- |
| Clang の排他注釈 | 直接違反を拒否。間接違反は合格 | 両違反を拒否。範囲終了後は受理 |
| Clang の負の能力 | 呼び出し側の注釈漏れを検出 | 両違反を拒否。範囲終了後は受理 |
| Rust の共有・可変借用 | 呼び出し側の型が合わずビルドを拒否 | 両違反を拒否。範囲終了後は受理 |

負の能力の対照は、入口に共有プールが開いていないという前提を明示した。同じ条件で Rust と C++ も保護できる。Mizume の効果は、提供元の規則を一度指定すると、内部の呼び出しごとに型や注釈を変更せず検査できる点にある。対照でもラッパーを共通の登録表から生成できる。実製品で登録表にまとめられない経路、値を保持する範囲とコピーの判断、規則を更新する初回・継続費用が残る場合に、エージェント比較へ進める。SDL の履歴だけでは比較を始める根拠は揃わない。 [Mizume の外部資源テスト](../../benchmarks/native/test_native_archive.py)

## 旧 ABI に合わせて複合データを引き渡す試験

SDL2 の `SDL_GetPreferredLocales` は、言語と国名の文字列、末尾の空レコードを配列と同じ割り当てで返す。この条件は、レコードを返す型だけでは表せない。SDL3 開発中に連続したレコードからポインタ配列へ変更され、結果が借用から所有へ再び変更された。SDL2 互換レイヤーは一時値を直接参照する浅いコピーを、文字列も含む新しい領域へのコピーへ改訂した。所有値へ戻った版では、さらに取得元の解放を追加した。 [SDL2 の公開条件](https://github.com/libsdl-org/sdl2-compat/blob/dd1e1e8134f87922e28922d85e6aef5fcf301e9b/include/SDL2/SDL_locale.h)・[SDL3 の形状変更](https://github.com/libsdl-org/SDL/commit/4f8c34840257aa83bf37cb19977376c744b0063e)・[互換レイヤーのコピー修正](https://github.com/libsdl-org/sdl2-compat/commit/dd1e1e8134f87922e28922d85e6aef5fcf301e9b)・[所有値の解放](https://github.com/libsdl-org/sdl2-compat/commit/eb998ef6bab2e1716fafd6831c08288c19e4dbbb)

固定する供給元は形状変更直前 `9be73ed`、イベントとスレッド単位の一時値、所有ポインタ配列に戻った `538adc5` の四点。公開ヘッダーでレコードと取得関数の型を確認する。所有権を引き継ぐ、借用中に一括コピーする、所有の取得元をコピー後に解放する、の三計画を、供給元と利用側が保証する形状・所有・終了条件から生成できるかを検証する。利用側が使うフィールドと旧 ABI を固定し、国名が空、複数レコード、末尾、取得失敗、割り当て失敗を独立に採点する。文字列は合成した固定入力を使う。ポインタが返却領域の外を指す候補は逆参照する前に拒否する。

供給元の契約に根拠がない場合は計画を保留する。C++ と Rust の対照も同じ契約からコードを生成できる。既存の手書き互換レイヤーと比べて移せる構築作業、共通の生成器と比べても残る導入・維持費をそれぞれ確かめる。最初は処理系に組み込まず、旧 ABI と所有権の受け渡しを同時に守れる範囲を確認する。

Clang で四時点の宣言を確認した。ロケールがイベント単位の一時値に変わった時点は、この関数の変更開始 `4f8c348` を使った。三つの生成経路を C、C++、Rust でビルドし、固定した SDL2 ヘッダーを別の翻訳単位から使う C 利用側で採点した。実ライブラリの代わりに、各時点の公開型と所有権に合わせた供給元を使った。 [イベント単位の公開宣言](https://github.com/libsdl-org/SDL/blob/4f8c34840257aa83bf37cb19977376c744b0063e/include/SDL3/SDL_locale.h)・[各条件の実測](../measurements/sdl/locale-abi-adaptation/results.json)

| 供給元が返す形 | 生成した動作 | 合格 |
| --- | --- | --- |
| 旧版と同じ所有付きレコード配列 | 追加の割り当てなしで引き渡す | 各方式 6/6 |
| イベント単位の一時ポインタ配列 | 一回の割り当てで文字列までコピーする | 各方式 6/6 |
| スレッド単位の一時ポインタ配列 | 利用側の処理中にコピーし、プールの解放は行わない | 各方式 6/6 |
| 所有付きポインタ配列 | 一括コピーし、割り当てに失敗した場合も取得元を一回解放する | 各方式 6/6 |

修正前の互換レイヤーは、空でない三条件で文字列が返却ブロックの外を指した。採点は外部のポインタを逆参照する前に拒否した。修正済みの互換レイヤーの該当三時点と三つの生成経路で、合否、コピー用の割り当て試行、取得元の解放時点は一致した。観測した範囲では、単一の ABI アダプターは C++・Rust の生成器でも構築できる。Mizume でさらに仕事を省ける候補は、既に承認した使用範囲と所有権を複数の API に適用し、依存更新時に再利用できるかにある。実装の組み込みは、導入費と維持費にその差が見込める実事例を確認してから判断する。

## 再現

SDL と Dear ImGui の履歴を取得し、リポジトリのルートで次を実行する。Clang で公開宣言を解析し、Clang と Rust で対照をコンパイルする。一時ディレクトリは終了時に削除される。

```sh
python3 -m benchmarks.compatibility.sdl.lifetime_history SDL IMGUI
python3 -m benchmarks.compatibility.sdl.locale_adapter SDL SDL2_COMPAT
```

[有効期間とコンパイラの比較](../../benchmarks/compatibility/sdl/lifetime_history.py)・[旧 ABI の採点](../../benchmarks/compatibility/sdl/locale_adapter.py)
