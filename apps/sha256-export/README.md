# sha256-export
<!-- authority: agent -->

信頼するSHA-256を64桁の16進数で指定し、一致した入力を名前付きファイルに保存する。入力を最大32 KiBずつ一度だけ読み、同じバイトをハッシュと一時出力に渡す。EOF、ハッシュ、入力と一時出力のクローズを確認してから、宛先と同じディレクトリで置き換える。

```sh
sha256-export downloaded.tar.gz verified.tar.gz "$expected_sha256"
sha256-export - verified.tar.gz "$expected_sha256" < downloaded.tar.gz
```

期待値の英字は大文字・小文字をどちらも受け付ける。入力と出力は各1 GiBまで。入出力に同じパスも指定できる。出力の `-` は通常のファイル名として扱う。空の入力も、期待値と一致すれば保存する。

成功は終了値0。ハッシュ不一致は65と `{"error":"sha256_mismatch"}`、上限の超過は65と `{"error":"limit_reached"}` を返す。期待値の形式違反は入力を開く前に使用法と終了値64を返す。メモリ確保の失敗は66、入出力エラーは74。すべての失敗で既存の宛先を維持する。通常の実行で標準出力は空。読取りや照合の診断は標準エラーに出す。最後の置換に失敗した場合は終了値74を返す。

期待値は配布元などの信頼した経路から取得する。確定した出力を後の工程で読み、他の書き手との調停が必要な場合は運用側で行う。 [配布物の例](../../docs/RELEASE.md#v030-の公開記録)・[成功時の置換](../../docs/PROTOCOL.md#成功時に出力ファイルを置換する)

## ビルド

[開発版](../../README.md#開発版の取得とビルド)をリポジトリのルートでビルドし、次を実行する。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/stdlib/sha256.spg.json" "$repo/stdlib/io.spg.json" \
   "$repo/apps/sha256-export/export.component.json" "$work/"
(
  set -eu
  cd "$work"
  "$repo/target/release/mizume" call export.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"export.component.json"}],"output":"sha256-export","receipt":"summary"}'
  printf '%s\n' "$work/sha256-export"
)
```
