# 二版の停留所カタログを同じC++プロセスで照会する
<!-- authority: agent -->

Mizumeで構造操作から静的ライブラリを発行する。C++利用側は二つの独立したデータ画像を所有し、それぞれを一度検査する。呼び出し時は画像と検索キーを読み取り専用で借りる。両方の入力範囲の確保、呼び出し中の寿命と非書き換え、旧版と新版の選択は利用側の責務。

## この試験で使う形式

画像は最大8 MiB。先頭の4バイトは `MZC1`。後続の32ビット・リトルエンディアン整数はキーの件数で、上限は65,536件。次に、キー、名前の各開始位置を32ビット整数として並べた対が件数分と末尾の番兵一つ続く。番兵の両数値は画像長。ある行の名前は次の対のキー開始位置まで。キーは符号なしバイト順で重複なく昇順に置き、1～1,024バイトとする。名前に空列を認める。キー・名前のUTF-8妥当性やデータの出所の確認は入力作成側が扱う。

`catalog_validate` の成功値は1。構造の範囲とキー順を検証し、失敗時は0を返す。`catalog_lookup` は事前検査を通過した同じ不変画像を受け取る。成功時は `size_t` の上位32ビットに名前開始位置、下位32ビットにバイト数を返す。名前は利用側の元画像から読める。未登録は `SIZE_MAX`、キー長違反やヘッダー・訪問行の不正は `SIZE_MAX - 1`。照会ごとの検査は訪問しない行の整列や重複に及ばない。

## 再現

空と非UTF-8を含む `byte_view_literal` のライブラリ発行に対応した64ビットのMizumeと、Clang、Python 3.11以降を使う。[MBTAの公開アーカイブ](https://github.com/mbta/gtfs-documentation/blob/master/reference/gtfs-archive.md) から2025年5月21日と2026年11月20日のZIPを取得し、絶対パスを指定する。入力のハッシュは `fixtures.py` で照合する。出力先 `$work` は実行前に存在しないパスを指定する。

```sh
python3 -m benchmarks.files.catalog_image.build "$mizume" "$work"
python3 -m benchmarks.files.catalog_image.fixtures "$old_zip" "$new_zip" "$work"
clang++ -std=c++17 -O3 -Wall -Wextra -Werror -I "$work" \
  benchmarks/files/catalog_image/client.cpp "$work/libcatalog.a" -o "$work/catalog-client"
"$work/catalog-client" "$work/old.mzc" "$work/next.mzc" "$work/expected.tsv"
```

Python標準のCSV読み取りから期待値を作る。Mizumeと独立C++対照を同じ画像と照会順で実行し、戻りの範囲同士と名前の実バイトを照合する。短いヘッダー、切断された画像、探索途中の不正な範囲、空と過長のキーも試す。画像の変換、入出力、事前検査、照会は測定時に分ける。照会は準備2周、本計測16周を7試行で実行し、両方式の順序を交替する。両方式とも外側の計測ループで呼び出しをまとめられないようにする。標準のCLI対話と同じ保証と費用を測る試験ではなく、同一プロセス内での埋込みと変更前後の照会を確認する。
