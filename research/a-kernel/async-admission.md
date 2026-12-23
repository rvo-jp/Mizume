# Rust の非同期処理を配布先の実行条件に照合する
<!-- authority: agent -->

既存の検索クレートは公開 trait に `async fn lookup(&self, key: &str)` を持つ。利用側は設定に応じて検索先を選ぶ。ローカル製品は選んだ処理をその場で実行する。ワーカー製品は検索処理を呼び出し元で作り、借用を保ったまま別スレッドへ渡し、スコープを抜ける前に結果を回収する。製品が承認するのは、ワーカーで選べる具体的な検索先の集合と、この実行方式である。検索クレートの公開 trait は維持する。

## 配布する入口で確かめる

[利用側](fixtures/async-admission/deployment.rs) は一つの宣言から、実際の配布物が使う選択肢と呼び分けを作る。選択先で `lookup` を呼び出してから、返った値を `Pin<Box<dyn Future<Output = Found> + Send + 'a>>` に変える。この変換が、現在のビルドで各入口の返す Future を借用期間内に移せることの根拠になる。別スレッドに渡す処理と回収する結果にも `Scope::spawn` が型制約を課す。一件でも満たせなければ、その宣言のワーカー製品は組み立てられない。許可する検索先を増やすときは宣言に型を載せる。呼び分けは宣言から生成される。診断を受けて他の検索先を承認する場合も、製品側が宣言を決める。 [Scoped threads の型と期間](https://doc.rust-lang.org/std/thread/struct.Scope.html#method.spawn)

[検索クレート](fixtures/async-admission/backend.rs) と利用側を分け、Rust 1.96.1 と 1.98.1 で同じ結果を確かめた。

| 入力または変更 | 観測した結果 |
| --- | --- |
| `Remote` と `Cached` をワーカー用に登録 | 両方がコンパイルされ、検索先ごとの値を返した。準備は呼び出し元で実行され、Future は別スレッドで完了した。`Cached` は `Rc` を保有するため `Sync` を満たさないが、準備時に必要な数値だけを取り出す。 |
| 呼び分けを `async move` の内側へ移す | `Cached` を含む選択器の参照を Future に保持するため、rustc が拒否した。`Remote` 一件で同じ遅延を行う対照は通り、準備もワーカーへ移った。 |
| `T: Lookup + Send + Sync` による汎用の入口に置き換える | 戻り値の `Send` 制約を導けず、rustc が拒否した。`Local` は `Send + Sync` を満たす型で、返す Future が中断をまたいで `Rc` を持つ。ローカル製品はこの処理を実行できた。 |
| スコープを使わない `thread::spawn` へ差し替える | 借用を伴うワーカー候補を rustc が拒否した。`Send` の照合に通った Future でも、この入口では `'static` を求められる。 |
| `Remote` の内部だけを改訂し、Future の中断をまたいで `Rc` を保持させる | 公開 trait を保っていても、旧宣言のワーカー製品が拒否された。同じ改訂でローカル製品はコンパイルされ、改訂前と同じ検索結果の値を返した。 |

型から確認するのは、実際に呼び出したメソッドが返す値を、その製品の実行方式へ渡せること。準備時の処理と最初の poll で実行する処理の配置は、型検査とは別に観測した。たとえば実装が `async fn` なら、本体は Future を poll するまで実行されない。準備を必ず呼び出し元で行う要件には、実装が同期の呼び出しで何を済ませるかという根拠も要る。 [Rust の async 関数](https://doc.rust-lang.org/reference/items/functions.html#async-functions)・[非スコープのスレッド起動](https://doc.rust-lang.org/std/thread/fn.spawn.html)

## 通常の Rust で共有できる範囲

Rust 1.96.1 では、同じ宣言と実行確認で `auto_enums 0.8.10` を使う対照も動かした。`prepare` に `#[auto_enums::auto_enum(Future)]` を付け、戻り値を `impl Future<Output = Found> + Send + 'a` に変え、各分岐で `Lookup::lookup(backend, key)` を直接返した。既存マクロが分岐の Future を一つの enum に包み、配布側のアダプタでのボックス化を省ける。両候補の実行に成功し、同じ `Remote` の改訂をワーカー製品で拒否した。呼び分けを実装ごとに書く作業は、通常の Rust の共有マクロと CI でも初回に集約できる。 [auto_enums の Future 生成](https://docs.rs/auto_enums/0.8.10/auto_enums/#stdcorefuture)

trait の管理者が公開する契約を選べるなら、戻り値に `Send` を明示した trait を用意できる。`dynosaur 0.3.1` と `trait-variant 0.1.3` でローカル版と `Send` 版の動的呼び出しを作れた。ここで生成する `Send` 版は実装型にも `Send` を要求するため、`Cached` と同じ型の登録には使えなかった。また、汎用の装飾をローカル版と条件付きの `Send` 版の両方に実装すると、生成された blanket impl と競合した。開いた集合で戻り値の型だけに条件を置く契約なら、Tower の `Service::Future` のように関連型へ出す設計も取れる。`Service` の関連型は固定の `Self` と `Request` に対する型であり、呼び出し時の受け手を借りる Future まで関連型として公開するなら、借用期間をライフタイム引数に持つ関連型などで表せる。 [Rust Async WG の trait variant の制約](https://blog.rust-lang.org/2023/12/21/async-fn-rpit-in-traits/#is-it-okay-to-use-async-fn-in-traits-what-are-the-limitations)・[dynosaur と trait-variant の併用](https://docs.rs/dynosaur/0.3.1/dynosaur/attr.dynosaur.html#use-with-trait_variant)・[Tower の Service](https://docs.rs/tower/0.5.3/tower/trait.Service.html)

Kernel に持たせる候補は、配布側がすでに管理する選択肢と実行方式を、生成する呼び分けと候補版のビルドにそのまま使うこと。公開 trait を改訂できない製品でも、具体的な検索先を登録できれば、既存コードに別の trait 実装を要求せずにまとめて照合できる。選択肢を定める仕事はどの方式でも残る。配布先が同じ宣言とビルド条件を使う限り、検索先や依存の版が増えても共通処理に個別の実装判断を追加する必要はない。製品ごとに実際の入口を生成してビルドする必要はあり、コンパイル済みの記録は別の版や構成へ持ち越せない。共有マクロと既存の CI を使った場合に比べ、追加で減る仕事はこの試作では確認していない。

## 再現

リポジトリのルートで実行する。外部クレートは不要。対照マクロの変更は上記の通りで、再現スクリプトは標準ライブラリを使う配布構成を検証する。

```sh
research/a-kernel/replay-async-admission.sh
```
