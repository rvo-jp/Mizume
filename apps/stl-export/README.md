# stl-export
<!-- authority: agent -->

バイナリSTLを検査し、合格した入力のバイト列を名前付きファイルに保存します。検査内容と最大入力1 GiBの条件は [stl-check](../stl-check/README.md) と共通です。

```sh
stl-export INPUT OUTPUT
stl-export - OUTPUT < model.stl
```

入力を開いた一回の読み取りで、検査と一時ファイルへのコピーを行います。検査と書き込みの成功後、宛先を同じディレクトリの一時ファイルから置換します。入力と宛先に同じパスも指定できます。形式エラーと入出力失敗では既存の宛先を維持し、診断を標準エラーへ書きます。成功は終了値0で返します。出力先の `-` はファイル名です。

出力ディレクトリを意図したものとして確保できる環境で使います。出力先を同時に置換する書き手との調停と、電源断後も結果が残る保証は別の運用要件です。 [コピーと発行の検証](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/studies/VERIFIED_BINARY_EXPORT.md)

## ビルド

開発版の処理系をビルドし、リポジトリのルートで実行します。

```sh
work="$(mktemp -d)"
cargo xtask app build stl-export "$work/bin"
```
