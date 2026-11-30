# parquet-footer
<!-- authority: agent -->

Parquetの先頭と末尾のマジック、末尾にあるメタデータ長を確かめ、その長さが示す元バイト列を名前付きファイルに保存する。この領域は通常、Thriftでエンコードされたメタデータで、末尾の長さとマジックを含まない。データ行は読み込まない。暗号化フッター `PARE` を拒否する。メタデータ内部やデータ行の検証には、出力を解釈する側のParquet読取処理を使う。 [Parquetファイル形式](https://parquet.apache.org/docs/file-format/)

```sh
parquet-footer rides.parquet rides.footer
```

通常ファイルを一度だけ開く。先頭4バイト、末尾8バイト、1バイトから8 MiBまでのメタデータを同じファイルから読む。出力は検査と入力の閉鎖が成功した後に置き換える。出力先には入力と別のパスを使う。同じパスを明示した場合も、成功時は指定先をメタデータで置き換える。

外側の形式が不正な場合は65と標準エラーに `{"error":"invalid_parquet_envelope"}` を返す。入出力の失敗は74、領域を確保できない場合は66、使用法の誤りは64。失敗時は以前の宛先を維持する。

## ビルド

[開発版](../../README.md#開発版の取得とビルド)の処理系を用意し、リポジトリのルートで実行する。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/apps/parquet-footer/footer.component.json" "$work/"
(
  cd "$work"
  "$repo/target/release/mizume" call footer.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"footer.component.json"}],"output":"parquet-footer","receipt":"summary"}'
)
```

[構造コンポーネントと保存条件](footer.component.json)・[範囲読み取りの指定](../../docs/PROTOCOL.md#同じファイルから指定範囲を読む)
