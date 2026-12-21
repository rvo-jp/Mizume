# sha256-file
<!-- authority: agent -->

通常ファイルまたは標準入力を最後まで読み、SHA-256を小文字の16進64桁と改行で標準出力に返す。公開された期待値と比較すれば、取得した配布物のバイト列を確認できる。

```sh
sha256-file mizume-0.3.0-source.tar.gz
cat mizume-0.3.0-source.tar.gz | sha256-file -
```

入力は1 GiBまで。入力を最大32 KiBずつ読み、64バイトの固定幅でハッシュを更新する。正常なEOFと入力のクローズを確認してから出力する。読取り上限の超過は終了値65、メモリ確保の失敗は66、入出力エラーは74。入力に失敗した場合はハッシュを出さず、診断を標準エラーに返す。 [標準ライブラリ](../../mizume/stdlib/README.md#sha256)・[配布物の期待値](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/RELEASE.md#v030-の公開記録)

## ビルド

[開発版](../../README.md#開発版の取得とビルド)をリポジトリのルートでビルドし、次を実行する。

```sh
work="$(mktemp -d)"
cargo xtask app build sha256-file "$work/bin"
(
  cd "$work/bin"
  printf '%s\n' "$work/sha256-file"
)
```
