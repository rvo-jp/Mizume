# csv-key-count
<!-- authority: agent -->

UTF-8のCSVからヘッダー名で列を選び、値ごとの出現件数を集計する。入力を一度読み、離れた行の同値も同じキーへ加える。結果はヘッダーなしの2列のCSVで、値のUTF-8バイト順に出力する。値は引用し、値に含まれる引用符、コンマ、タブ、改行をCSVとして保持する。

```sh
printf 'id,kind\n1,A\n2,B\n3,"A"\n' | csv-key-count - - kind
```

```csv
"A",2
"B",1
```

`csv-key-count INPUT OUTPUT COLUMN` の入力または出力に `-` を指定すると、それぞれ標準入力・標準出力を使う。実際に `-` という名前のファイルは `./-` と指定する。ファイルへ保存すると、標準出力に `{"counted":3}` のようなデータレコード数を返す。

列名の欠落や重複、データレコードの列数の不一致、不正な引用・UTF-8を拒否する。ヘッダーだけなら出力は空。論理レコード番号はヘッダーを1とし、引用内の改行は同じレコードとして扱う。入力は最大1 GiB、一つの論理レコードは最大1 MiB。集計は8,192種、保持するキー本体は合計256 KiB、出力は最大1 MiB。キー本体は外側の引用符を除いたCSV表現で、値に含まれる引用符は二重化した2バイトを数える。検証と書き込みに成功してから保存先を置き換え、検証に失敗した場合は標準出力にも集計結果を送らない。 [診断と共有する列処理](../../stdlib/README.md#csv_projection)・[集計の操作](../../docs/PROTOCOL.md#借用したキーで件数を集計する)

## ビルド

[開発版のビルド](../../README.md#開発版の取得とビルド)後、リポジトリのルートで実行する。構造コンポーネントを組み立て、保存条件を検査してから実行ファイルを発行する。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/stdlib/text.spg.json" "$repo/stdlib/io.spg.json" \
   "$repo/apps/csv-key-count/count.component.json" "$work/"
(
  set -eu
  cd "$work"
  "$repo/target/release/mizume" call count.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"count.component.json"}],"output":"csv-key-count","receipt":"summary"}'
  printf 'id,kind\n1,A\n2,B\n3,"A"\n' | ./csv-key-count - - kind
)
```
