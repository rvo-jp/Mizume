# zip-store
<!-- authority: agent -->

ファイルまたは標準入力を読み、非圧縮の単一メンバーを持つZIPを生成する。入力は一度だけ読み、EOF後にCRC-32とサイズを確定してから、名前付きの宛先に配置する。

```sh
zip-store calendar_dates.csv service-days.zip calendar_dates.csv
cat calendar_dates.csv | zip-store - service-days.zip 運行日.csv
```

メンバー名は1〜128バイトのUTF-8で、ZIP内の一つのファイル名になる。空白を含む場合はシェルで引用する。パス区切り文字、コロン、ASCII制御文字、名前全体が `.` または `..` の指定は拒否する。ZIPは非圧縮、暗号化なし、固定の日時を持つZIP32。出力全体は1 GiBまで。

データの手前のヘッダーにはサイズとCRCを置かず、末尾のデータ記述子と中央ディレクトリに保存する。通常ファイルとして配置したZIPをPython、Info-ZIP、libarchiveで確認した。先頭から順に解凍する一部のAPIでは、境界情報が末尾にある非圧縮メンバーを扱えない。 [ZIP仕様 §4.3.9](https://pkware.cachefly.net/webdocs/casestudies/APPNOTE.TXT)・[独立デコーダーによる確認](../../benchmarks/files/test_zip_store.py)

名前が不正なら `invalid_member_name`、入出力上限を超えれば `limit_reached` を標準エラーへ返し、終了値は65。入出力の失敗は74、引数の個数が違えば64。入力がEOFに達するまで、前の宛先を使い続けられる。 [出力の確定規則](../../docs/PROTOCOL.md#eofで先頭と末尾を確定する)

## ビルド

このコンポーネントと同じ版の処理系を [開発版の手順](../../README.md#開発版の取得とビルド) で用意し、リポジトリのルートで実行する。

```sh
repo="$PWD"
dir="$(mktemp -d)"
cp "$repo/stdlib/text.spg.json" "$repo/stdlib/png_scan.spg.json" "$repo/stdlib/io.spg.json" \
   "$repo/apps/zip-store/store.component.json" "$dir/"
(
  set -eu
  cd "$dir"
  "$repo/target/release/mizume" call archive.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"store.component.json"}],"output":"zip-store","receipt":"summary"}'
  printf '%s\n' "$dir/zip-store"
)
```
