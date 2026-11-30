# jsonl-salvage
<!-- authority: unknown -->

JSON Lines から正常な行を取り出して出力ファイルを作る。正常な行には、文字列や数値などのスカラー値も含む。行は入力と同じ順序に並び、CRLF や末尾のLFの有無を含めて元のバイトを保持する。空行、文法に反する行、不正な UTF-8 を含む行、入れ子が64段を超えた行は除く。 [行を検査する仕様](../jsonl-check/README.md)

```sh
jsonl-salvage incoming.jsonl recovered.jsonl
jsonl-salvage -- -incoming.jsonl recovered.jsonl
jsonl-salvage --help
```

読み取りと書き込みが完了すると、出力ファイルを確定して終了値0と JSON を標準出力へ返す。入力が空の場合や全行を除いた場合は、空の出力ファイルを作る。入力と同じパスを出力に指定すると、選別済みのファイルに置き換わる。

```json
{"kept":2,"discarded":3,"error":null}
```

次の失敗では既存の出力を保持し、`kept` と `discarded` を0として標準エラーへ報告する。引数の誤りは終了値64で、使用法を標準エラーへ書く。

| 失敗 | 終了値 | `error` |
| --- | ---: | --- |
| 入力・出力の1 GiBまたは一行の1 MiBの上限超過 | 65 | `limit_reached` |
| 入力や出力のための領域を確保できない | 66 | `resource_exhausted` |
| 通常ファイルを開けない、読み書きや置換に失敗した | 74 | `io_failed` |

入力に `-` を指定すると標準入力を使う。 出力に `-` を指定すると、すべての入力を処理した後に正常な行だけを標準出力へ送る。 件数は通常ファイルへ出力する場合に報告する。 `-` という名前のファイルを指定する場合は `./-` を使う。

```sh
printf 'broken\n{"ok":1}\n' | jsonl-salvage - -
```

## ビルド

[開発版をビルド](../../README.md#開発版の取得とビルド)し、リポジトリのルートで次を実行する。構造の組み立てから実行ファイルの生成までを行い、保存した終了値・出力・入力と宛先の状態を発行前に照合する。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/stdlib/text.spg.json" "$repo/stdlib/io.spg.json" "$repo/apps/jsonl-salvage/salvage.component.json" "$work/"
(
  set -eu
  cd "$work"
  "$repo/target/release/mizume" call salvage.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"salvage.component.json"}],"output":"jsonl-salvage","receipt":"summary"}'
  printf '{"city":"東京"}\ninvalid\nnull' > incoming.jsonl
  ./jsonl-salvage incoming.jsonl recovered.jsonl
  cat recovered.jsonl
)
```

[構造コンポーネントと保存条件](salvage.component.json)・[出力の保持試験](../../benchmarks/files/test_jsonl_salvage.py)
