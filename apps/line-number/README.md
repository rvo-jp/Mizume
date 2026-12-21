# line-number
<!-- authority: agent -->

行番号は [読み取り操作が渡す値](../../docs/reference/FILE_IO.md#一行ずつ借りる)を使う。

入力の各行に、1から始まる十進の行番号とタブを付ける。空行も数える。元の行のバイトとLFを保ち、末尾にLFを追加しない。UTF-8 である必要はない。

```sh
line-number incoming.log numbered.log
printf 'first\n\nlast' | line-number - -
```

`-` は標準入力または標準出力、`./-` は文字どおりのファイル名。入力は1 GiB、一行は1 MiB、出力は4 GiBまで。全入力の処理が成功した後で宛先を置換するか、標準出力へ送る。引数が不正なら終了値64と使用法を、上限超過・容量確保の失敗・入出力の失敗なら65・66・74と標準エラーへのJSON診断を返す。 [入出力診断](../../mizume/stdlib/README.md#file_status)

## ビルド

[開発版をビルド](../../README.md#開発版の取得とビルド)し、リポジトリのルートから実行する。保存した終了値、出力、変更後のファイルを照合して実行ファイルを発行する。

```sh
work="$(mktemp -d)"
cargo xtask app build line-number "$work/bin"
(
  cd "$work/bin"
  printf 'first\n\nlast' | ./line-number - -
)
```

[アプリの構造と保存条件](number.component.json)・[行の出力を組み立てる操作](../../docs/reference/FILE_IO.md#読み取りと同時に行を選ぶ)・[ネイティブ照合](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/files/test_line_number.py)
