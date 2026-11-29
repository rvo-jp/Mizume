# delimited-check

データの取り込み前に、CSV または TSV の引用符と列数を確認する。すべての論理レコードの列数が先頭レコードと一致すると受理する。行全体をメモリに保持せず、引用内の改行や大きなフィールドを扱う。 [CSV の形式](https://www.rfc-editor.org/rfc/rfc4180.html)・[同じ用途の qsv validate](https://github.com/dathere/qsv/blob/master/docs/help/validate.md)

## 入力と結果

現行のコマンドはファイルパスと形式を指定する真偽値を受け取る。`false` は CSV、`true` はタブ区切りで同じ引用規則を適用する TSV。引用内の区切り文字・改行と二重に記した引用符を受け入れる。レコード末尾は LF または CRLF、最終レコードの改行は省略できる。空ファイルは0件、空行は空の1列を持つレコード。見出しがある場合も通常のレコードとして数える。ペイロードはバイト列として扱い、NUL を拒否する。

標準出力に JSON を一行出す。`records` は確定したレコード数、`columns` は先頭の確定レコードの列数。入力に不整合がある場合は `error` に理由、`byte` に先頭から0始まりのバイト位置を出し、終了値65を返す。列数の不一致はレコードを閉じる LF または EOF の位置、閉じていない引用は EOF の位置を示す。正常終了の値は0。保存条件には終了値、標準出力の JSON と標準エラーの内容を記録する。

読み込みの作業バッファは128 KiB、入力上限は1 GiB。引数の形式違反、ファイル操作の失敗、上限超過では処理系の終了値を返し、標準出力は空になる。ファイル走査は終端まで行う。途中で形式の誤りを見つけた後は、その診断位置を保持する。

## ビルドと実行

[開発版をビルド](../../README.md#開発版の取得とビルド)し、リポジトリのルートで実行する。構造操作の最初に、固定したハッシュで `delimited` モジュールを取り込む。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/stdlib/delimited.spg.json" "$work/"
(
  set -eu
  cd "$work"
  "$repo/target/release/mizume" session checker.spg.json \
    < "$repo/apps/delimited-check/program.jsonl" > session.jsonl
  "$repo/target/release/mizume" call checker.spg.json deliver \
    '{"revision":2,"edits":[],"output":"delimited-check"}'
  printf 'city,country\r\n"Tokyo",Japan\r\n' > input.csv
  ./delimited-check input.csv false
)
```

```json
{"records":2,"columns":2,"error":null,"byte":null}
```

公開する `delimited_report` の意味はアプリの実行形態から分離する。区切り形式の状態更新は[標準ライブラリ](../../stdlib/README.md)に、ファイル走査・JSONの表記と終了値は [CLI の構造操作](program.jsonl) に置く。 [独立した実行検査](../../benchmarks/files/test_delimited_check.py)
