# delimited-check
<!-- authority: agent -->

データを取り込む前に、CSV または TSV の列数、引用符、文字コードを検査する。すべての論理レコードの列数が先頭レコードと一致することを確認する。入力バッファは128 KiB、通常ファイルの読み取り上限は1 GiB。行全体を保持せず、引用内の改行や大きなフィールドを扱う。 [CSV の形式](https://www.rfc-editor.org/rfc/rfc4180.html)

## 使い方

```sh
delimited-check --format csv input.csv
delimited-check --format tsv input.tsv
delimited-check --help
```

レコード末尾は LF または CRLF。最終レコードの改行は省略できる。TSV も CSV と同じ引用規則を使い、引用内の区切り文字と改行、二重に記した引用符を受け入れる。見出しも1レコードとして数える。空ファイルは0件、空行は空の1列を持つレコード。UTF-8 を検証し、先頭の BOM をレコードから除外する。NUL は拒否する。名前が `-` で始まるファイルを渡す場合は、形式を指定した後に `--` を置く。

| 結果 | 終了値 | 出力 |
| --- | ---: | --- |
| 正常 | 0 | 標準出力に JSON 一行 |
| ヘルプ | 0 | 標準出力に使い方 |
| 引数の誤り | 64 | 標準エラーに使い方 |
| 内容の不正または読み取り上限超過 | 65 | 標準エラーに JSON 一行 |
| 読み取り用バッファを確保できない | 66 | 標準エラーに JSON 一行 |
| 開けないパス、通常ファイル以外、読み取りの失敗 | 74 | 標準エラーに JSON 一行 |

`records` は確定したレコード数、`columns` は先頭の確定レコードの列数。内容に不整合があれば `error` に理由、`byte` に入力の先頭から0始まりのバイト位置を返す。途中で終わった UTF-8 や閉じていない引用では EOF の位置を示す。列数の不一致ではレコードを閉じる LF または EOF の位置を示す。読み取り自体に失敗すると件数と列数は0、位置は `null` になり、理由は `read_limit`、`resource_exhausted`、`read_failed` のいずれか。形式の誤りが確定すると、その時点までの結果を返す。受理には EOF での検査が必要。開いた時点で上限を超える通常ファイルは、内容を読む前に拒否する。先読みした区間内で停止が決まった場合も、読み込んだバイトはすべて予算を消費する。 [停止と読み取り予算](../../docs/DESIGN.md#容量を指定したファイルの畳み込み)

macOS arm64 では、開始8バイトで形式エラーが確定する256 MiBの入力で、処理時間の中央値が1,081 msから2.5 msになった。正常な32 MiBの入力では両版とも約243 msだった。同じ処理系で生成した二つの版を順序を交替して7回ずつ実行し、すべての終了値と出力の一致を確認した。 [入力と各試行](../../docs/measurements/delimited-check/early-stop/results.json)

`INPUT` に `-` を指定すると標準入力から読み取る。たとえば `printf 'city,country\nTokyo,Japan\n' | delimited-check --format csv -` で2件を検査する。形式違反が確定すると入力が開いていても診断を返す。成功判定はEOFを待つ。名前が `-` のファイルには `./-` を使う。

## 発行前に検証する条件
<!-- authority: user -->

標準出力と診断を保存条件として記録し、発行前にその条件と実行結果を照合する。

## ビルドと検証
<!-- authority: agent -->

[開発版をビルド](../../README.md#開発版の取得とビルド)し、リポジトリのルートで実行する。アプリは構造化したコンポーネントとして保存する。処理系は標準モジュールのハッシュを照合し、公開名から参照を解決する。ネイティブ実行ファイルの終了値と標準出力・標準エラーを保存済みの条件と照合して発行する。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/stdlib/text.spg.json" "$repo/stdlib/io.spg.json" "$repo/apps/delimited-check/checker.component.json" "$work/"
(
  set -eu
  cd "$work"
  "$repo/target/release/mizume" call checker.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"checker.component.json"}],"output":"delimited-check","receipt":"summary"}'
  printf 'city,country\r\n"Tokyo",Japan\r\n' > input.csv
  ./delimited-check --format csv input.csv
)
```

```json
{"records":2,"columns":2,"error":null,"byte":null}
```

区切り形式と文字コードの検査は[標準ライブラリ](../../stdlib/README.md)が担当する。ファイル走査、JSON の表記と終了値、発行条件は [CLI のコンポーネント](checker.component.json)に記録する。 [発行と実行の試験](../../benchmarks/files/test_delimited_check.py)
