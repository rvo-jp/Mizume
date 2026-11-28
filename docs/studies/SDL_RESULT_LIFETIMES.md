# SDL の受け取り値の有効期間を引き継ぐ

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

## 再現

SDL と Dear ImGui の履歴を取得し、リポジトリのルートで次を実行する。Clang を使って宣言を解析し、一時ディレクトリを終了時に削除する。

```sh
python3 -m benchmarks.compatibility.sdl.lifetime_history SDL IMGUI
```

[再現コード](../../benchmarks/compatibility/sdl/lifetime_history.py)
