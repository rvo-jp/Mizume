# 複数の Rust HTTP 入口で応答の宣言を共有する

日次帳票と月次帳票の二つの入口で、JSON の読取りと行数の検査を共有する。両方でハンドラーは `Result<Json<Report>, RuleError>` を返す。行数がゼロの場合は `422 application/json` にする。構文上正しい JSON の行数が文字列の場合は、Axum の `Json` がハンドラーを呼ぶ前に `422 text/plain` を返す。公開する応答を調べるときは、ハンドラーの型と、実際のルートに組み込まれた入力処理の両方が根拠になる。 [Axum の JSON extractor](https://docs.rs/axum/0.8.9/axum/struct.Json.html)

実行時のルートと OpenAPI を `OpenApiRouter` と `routes!` で同じ二つのハンドラーから生成した。Utoipa の `responses(JsonInputErrors, RuleError)` に二つの宣言を渡すと、両方のルートで `422` の `application/json` だけが残った。実行して取得した `text/plain` の応答が欠けていた。応答の生成を一つの登録に集約できても、同じステータスに複数の媒体があるときの合成規則は必要になる。 [Utoipa の `IntoResponses`](https://docs.rs/utoipa/5.5.0/utoipa/trait.IntoResponses.html) ・ [utoipa-axum のルート登録](https://docs.rs/utoipa-axum/0.2.0/utoipa_axum/router/struct.OpenApiRouter.html#method.routes)

## 機械的に共有できる規則

入口で使われる段階が確定し、それぞれの応答が既に記述されている場合、ステータスごとに一つの応答を作り、その中に媒体ごとの本文スキーマを集められる。前の段階で拒否されることがあるため、宣言した段階の和は、到達条件まで確かめる前は起こり得る応答の上限として扱う。ステータスと媒体の組が異なれば、二つの候補を一つの値から選ぶ仕事は生じない。実際のコードは、明示したステータスと `text/plain`・`application/json` だけを対象にし、両方の媒体を含む `422` の記述を二つの入口へ同じ Rust モジュールから渡した。製品ルールのステータスは、Rust の応答処理と OpenAPI の生成が同じ定数を使う。正しい行数、ゼロ、型の違う行数で、修正前後のステータス・媒体・本文は同じだった。 [OpenAPI の Response Object](https://spec.openapis.org/oas/v3.1.1.html#response-object)

媒体が重なる場合、本文の受入集合の和は JSON Schema の `anyOf` で表現できる。`oneOf` には互いに排他的な根拠が要る。たとえば必須フィールドが `code` だけの開いたスキーマと、`code` と `detail` のスキーマなら、両方を持つ本文は二つのスキーマに合格し得る。その本文を `oneOf` に入れると拒否される。ヘッダーと本文の対応を契約に含める場合には、応答全体のヘッダーをどの条件で約束できるかも必要になる。試作は媒体の重複、参照で記述した応答、ヘッダー・リンク・拡張を含む応答を保留する。 [JSON Schema の合成規則](https://json-schema.org/understanding-json-schema/reference/combining)

## どこまでが配布物の根拠になるか

組み上がった Axum ルートに `DefaultBodyLimit::max(8)` を追加したところ、先の対照で成功していた入力が `413` になった。OpenAPI とハンドラーの戻り値には同じ応答宣言を使った。合成結果を公開される全応答の根拠に使うには、追加の拒否を返せる層と、その層が実際の配布構成で選ばれる条件も確かめる。今回の対照は、正しい `Content-Type`、構文上正しい JSON、短い本文の三つの具体例で `200`・`422` の対応を確かめた。`413` は、その入力を拒否する設定を追加して別に観測した。 [Axum の本文制限](https://docs.rs/axum/0.8.9/axum/extract/struct.DefaultBodyLimit.html)

通常の Rust でも、既知の応答を Utoipa の共有 `IntoResponses` に集約すれば、次の入口で同じ合成を繰り返す必要がない。Kernel の追加効果を比較するなら、別々の Rust モジュールが保守する入口について、登録済みの応答宣言を実際の層と自動で照合し、再利用できる組と根拠が足りない組を特定できるかが対象になる。今回の試作では層の申告に必要な作業と、実際の製品群における削減件数は測定していない。

## 再現

Rust 1.96.1、Axum 0.8.9、Utoipa 5.5.0、utoipa-axum 0.2.0 で確認した。ルーターをそのまま呼び出す Rust テストなので、ポートは開かない。

```sh
cargo test --locked --manifest-path research/a-kernel/fixtures/http-responses/Cargo.toml
```
