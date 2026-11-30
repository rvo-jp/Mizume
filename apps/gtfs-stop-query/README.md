# gtfs-stop-query
<!-- authority: agent -->

`stops.txt` を検査して一度だけ索引を作り、入力した停留所IDごとに名前を返します。標準入力を開いたまま、一件ずつ問い合わせできます。

```sh
printf '1\nmissing\n' | gtfs-stop-query stops.txt -
```

二番目の引数は問い合わせファイルか標準入力の `-` です。一つの要求はCSVの一欄と終端のLFで構成します。カンマや引用符を含むIDは通常のCSVと同じように引用します。応答は二欄のCSVです。

| 一欄目 | 二欄目 |
| --- | --- |
| `found` | 検査済みの停留所名 |
| `missing` | 空欄。IDは未登録 |
| `unnamed` | 空欄。IDは登録済み |
| `invalid` | 空欄。要求の形式または文字コードが不正 |

終端のLFを含む完全な応答を作り、一件ずつ標準出力へ送ります。要求の本文は最大1,024バイト、応答は末尾のLF込みで4,096バイト。セッションの入出力はそれぞれ16 MiBと64 MiBです。未終端の要求や上限超過では終了値65、入出力の失敗では74です。それまでに受け取った応答は利用できます。

カタログの上限は入力1 GiB、物理行1 MiB、65,536件、キー2 MiB、名前4 MiBです。名前が空の記録を保持し、IDの重複を拒否します。 [索引と借用の規則](../../docs/PROTOCOL.md#行のキーを所有する索引を構築する)・[行単位の応答規則](../../docs/PROTOCOL.md#受け取った行ごとに標準出力へ応答する)

## ビルド

開発版の処理系をビルドし、リポジトリのルートから次を実行します。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/stdlib/text.spg.json" \
   "$repo/apps/gtfs-stop-query/stop-query.component.json" "$work/"
(
  cd "$work"
  "$repo/target/release/mizume" call stop-query.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"stop-query.component.json"}],"output":"gtfs-stop-query","receipt":"summary"}'
)
```

[構造と発行条件](stop-query.component.json)・[標準入力を開いたクライアントの検査](../../benchmarks/file_folds/test_stdout_frames.py)

承認済みのGTFSのZIPから取込を始める場合は、[表を検査して置き換える手順](../../docs/studies/INTERACTIVE_LINE_OUTPUT.md#承認済みzipから表を一件だけ確定する)を参照してください。
