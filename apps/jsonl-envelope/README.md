# jsonl-envelope
<!-- authority: unknown -->

JSON Lines の各値を検査し、1から始まる行番号を持つ `{"line":…,"value":…}` に包む。JSONの値のバイトをそのまま残し、入力にあったLFだけを付ける。空入力は空出力になる。

```sh
jsonl-envelope events.jsonl numbered.jsonl
printf '[1, 2]\n"東京"\n' | jsonl-envelope - -
```

`-` は標準入力または標準出力。入力は1 GiB、一行は1 MiB、出力は4 GiBまで。形式の誤りは最初の行番号と理由を標準エラーにJSONで返す。入出力や容量の失敗では行番号を `null` にする。全入力の処理に成功した後で宛先を置換するか、標準出力へ送る。 [JSON の診断](../../stdlib/README.md#json)・[入出力の診断](../../stdlib/README.md#file_status)

## ビルド

[開発版をビルド](../../README.md#開発版の取得とビルド)し、リポジトリのルートで実行する。実行条件を照合したバイナリを作業先に発行する。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo"/stdlib/{text,io}.spg.json "$repo/apps/jsonl-envelope/envelope.component.json" "$work/"
(
  set -eu
  cd "$work"
  "$repo/target/release/mizume" call envelope.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"envelope.component.json"}],"output":"jsonl-envelope","receipt":"summary"}'
  printf '[1, 2]\n"東京"\n' | ./jsonl-envelope - -
)
```

[アプリの構造と保存条件](envelope.component.json)・[ネイティブ照合](../../benchmarks/files/test_jsonl_envelope.py)
