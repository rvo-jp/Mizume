# zip-member
<!-- authority: agent -->

ローカルZIPから指定名の一件を取り出し、展開したバイトが承認したSHA-256と一致したときに保存する。ターミナルから渡したメンバー名はZIPの名前欄とバイト単位で照合する。出力先は呼び出し側が指定する。

```sh
zip-member MBTA_GTFS.zip stops.txt stops.txt "$approved_member_sha256"
```

単一ディスク・末尾コメントなしのZIP32と、固定長のZIP64終端・ロケーターを持つアーカイブを扱う。ZIP64では中央ディレクトリのローカルヘッダー位置を64ビットから解決する。各エントリの圧縮長・展開長・ディスク番号は従来欄を使う。選択するメンバーはStoredまたはDeflateで、圧縮・展開とも各2 MiBまで。中央ディレクトリは64 KiB、入力から読む合計は2,228,291バイトまで。 [PKWARE ZIP仕様 §4.3、§4.5.3](https://pkware.cachefly.net/webdocs/casestudies/APPNOTE.TXT)

署名付きのデータ記述子は、選択項目がZIP64でローカル位置を指定する場合に24バイト、その他の場合に16バイトを使う。前者の局所ヘッダーにZIP64追加欄があれば、PyTorchで観測した自身の位置と一致する8バイト欄を受理する。両形式の記述子が一つのアーカイブに混在できる。Mizumeの `zip-store` が生成したUTF-8名と空のメンバーも扱える。 [PyTorchのZIP保存形式](https://docs.pytorch.org/docs/2.15/notes/serialization.html)・[zip-store](../zip-store/README.md)

同じファイルを開いたまま末尾・中央索引・選択された項目を読む。索引内の指定名とローカルヘッダーを照合し、次のローカルヘッダーまでの範囲に収める。選択項目のCRCとSHA-256は、入力を閉じた後に保存予定のバイトから計算する。整合性検査の範囲は中央ディレクトリと選択した項目。承認の対象は選択項目の展開バイト。入力の名前と内容、出力の名前は実行中に保つ。 [位置指定読取り](../../docs/PROTOCOL.md#同じファイルから指定範囲を読む)・[出力先の検査](../../docs/PROTOCOL.md#宛先を通常ファイルに限定する)

成功は終了値0。要求したメンバーがなければ67、名前・SHA-256の引数が不正なら64。形式・容量・検査の失敗は65で、CRCまたは承認ハッシュの不一致には `crc_mismatch` または `sha256_mismatch` を標準エラーへ返す。メモリ確保の失敗は66、入出力の失敗は74。失敗時は従来の宛先を保持する。

## 発行

ZIP32版の実行ファイルと承認した展開アーカイブは、`v0.11.0` の両arm64添付にある。現行ソースのZIP64対応版も、同じ処理系と固定zlibをリンクした展開アダプターで発行できる。固定したアーカイブの値はコンポーネントで確認できる。 [技術プレビューの取得](https://github.com/rvo-jp/Mizume/releases/tag/v0.11.0)・[コンポーネント](extract.component.json)・[プラットフォーム別のzlib生成環境](../pmtiles-tile/README.md#発行)

```sh
work=$(mktemp -d)
sh tools/build_zlib_archive.sh apps/zip-member/native/archive.c "$zlib_git" "$work/archives"
MIZUME_NATIVE_ARCHIVES="$work/archives" \
  python3 tools/build_application.py zip-member --mizume "$mizume" --directory "$work/application"
python3 tools/build_application.py zip-store --mizume "$mizume" --directory "$work/writer"
python3 -m benchmarks.files.zip_member "$work/application/zip-member" "$work/writer/zip-store"
```

[実際のMBTA二版の照合](../../docs/studies/POSITIONED_FILE_INPUT.md#同じ入力から承認したzipメンバーを発行する)
