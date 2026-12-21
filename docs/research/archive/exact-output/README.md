# WAVE全体を承認したダイジェストで照合する試作

対象処理系は `9b32838c`。承認値は独立に組み立てたWAVEの全バイトから求める。実際に発行する一時ファイルを読み、指定したSHA-256と照合したあと、そのファイルを発行する。Mizumeの二工程の対照は既存の `wav-wrap` と `sha256-export` をつなぐ。Rustの対照は同じ一時ファイルをRustCryptoの `sha2` で照合する。

[固定入力・環境の再現手順](https://github.com/rvo-jp/Mizume/tree/8c1a43efa35bb7c3d458ae38098c089d0150e258/docs/research/archive/verified-output)と同じ録音を `recording`、対象チェックアウトを `repo`、この実験の保存ディレクトリを `study` とする。対象リポジトリのルートで実行する。

```sh
work=$(mktemp -d)
cargo build --release --locked -p mizume
cargo build --release --locked --manifest-path "$study/Cargo.toml"
cargo xtask app build wav-wrap "$work/writer"
cargo xtask app build sha256-export "$work/export"
python3 "$study/reproduce.py" "$repo" "$recording" \
  "$repo/target/release/mizume" "$work/writer/wav-wrap" "$work/export/sha256-export" \
  "$study/target/release/exact-wave-control"
```

二つのサンプルを入れ替えた候補を拒否し、旧出力を保持することを両単一過程で確認する。録音のPCM一回分と四回分について三方式の実行順を循環させ、出力バイトを全回照合する。先頭二巡は時間に含めない。
