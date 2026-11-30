# merge-lines
<!-- authority: unknown -->

バイト列の順に並んだ二つのファイルを行単位で併合する。両方に同じ行があれば両方を書き出す。各入力の順序を読みながら確認し、順序違反があれば出力先を置き換えずにエラーを返す。

```sh
printf 'apple\npear\n' > left
printf 'banana\npear\n' > right
merge-lines left right merged
```

行の比較にはLFを除いたバイト列を使う。最初に異なるバイトを符号なしの数として比較し、片方がもう片方の接頭部なら短い方が先になる。CRやNULもバイト列の一部として保つ。出力では各行をLFで終える。入力の最後の行にLFがなければ追加する。上の例では `apple`、`banana`、`pear`、`pear` の四行を書き、標準出力に `{"rows":4}` を返す。

順序違反は終了値65。標準エラーには違反した側と、その入力で先頭を1とした行番号を含める。

```json
{"error":"right_unsorted","line":2}
```

各入力は1 GiB、一行はLFを除いて1 MiBまで。出力上限は2 GiBと、末尾に追加するLFの最大2バイト。容量超過や入出力の失敗の場合は行番号を `null` として返す。両入力の検査と書き出しに成功した場合に出力を置き換える。宛先は入力と同じパスも使える。 [入出力診断](../../stdlib/README.md#file_status)

入力のどちらか一方に `-` を指定すると標準入力を使う。両方で指定すると終了値74を返す。出力に `-` を指定した場合は、両入力の処理が成功した後に結果の行だけを標準出力へ送る。通常ファイルへの出力では件数を報告する。`-` という名前のファイルには `./-` を使う。

```sh
printf 'apple\npear\n' | merge-lines - right -
```

## ビルド

[開発版のビルド](../../README.md#開発版の取得とビルド)後、リポジトリのルートで実行する。保存した終了値、出力、診断、ファイル状態を照合してから実行ファイルを配置する。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/stdlib/io.spg.json" "$repo/apps/merge-lines/merge.component.json" "$work/"
(
  set -eu
  cd "$work"
  "$repo/target/release/mizume" call merge.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"merge.component.json"}],"output":"merge-lines","receipt":"summary"}'
  printf 'apple\npear\n' > left
  printf 'banana\npear\n' > right
  ./merge-lines left right merged
  cat merged
)
```

[構造と発行条件](merge.component.json)・[独立したバイト順の照合](../../benchmarks/files/test_merge_lines.py)
