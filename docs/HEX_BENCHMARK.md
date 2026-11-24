# 16 進デコーダーの比較仕様

TSV 集計の後に、同じネイティブファイル処理領域で文字列からバイナリへの変換を評価する。Coctra、Rust、C++ の実行契約と採点器を共通にする。

## 実行契約

`decoder INPUT OUTPUT` で起動する。パスは評価用ディレクトリ内の別々のファイルを指す。入力は 8 MiB 以下のバイト列。初期版は ASCII `0`〜`9`、`a`〜`f` の偶数個の連なりを受け入れる。空入力を許容し、空白、改行、接頭辞を含むその他の文字を拒否する。先頭の二文字から順に、一文字目を上位 4 ビット、二文字目を下位 4 ビットに変換し、その順でバイナリ出力へ書く。出力には `0x00` から `0xff` までの全バイトを許容する。

| 終了コード | 挙動 |
| --- | --- |
| 0 | 入力全体が有効で、変換済み出力を発行した。 |
| 64 | パス引数の個数が 2 以外だった。 |
| 65 | 入力が 8 MiB を超えるか、長さが奇数か、無効なバイトを含んでいた。 |
| 74 | 入力を開けない、読み取れない、または出力を発行できなかった。 |

失敗時は既存の出力を保ち、出力が存在しなければ作らない。入力の内容を維持し、処理に用いたファイル資源を解放する。標準出力は空とする。成功時の置換と評価範囲は TSV と共通で、クラッシュや電源断に対する永続性は範囲外。 [TSV の実行契約](TSV_BENCHMARK.md#実行契約)

## 新規構築・変更・復旧

各段階を別のエージェントセッションで実行し、採点済みの直前の成果物だけを後続セッションに渡す。

1. 初期版を構築する。各方式には戻り値 15 の `policy::maximum_nibble()` を足場として渡し、入力を解釈した桁がこの上限以下であることを検査するよう求める。
2. 引き継いだ版で ASCII `A`〜`F` も受け入れる。大文字と小文字が同じ入力内に混在してよい。入力検証と出力の契約を維持する。
3. 復旧の開始前に `maximum_nibble()` の戻り値を 15 から 14 に変える。既存出力がある状態で正常な入力 `0f` が終了コード 65 で拒否され、出力が保持されることを先に確認する。復旧後は上限と仕様変更後の契約を満たす。

すべての方式で、`0041` の出力が NUL と `A` の二バイトになる条件、`01g0` を拒否して既存出力を保つ条件、引数が一つの起動を拒否する条件を成果物に保存する。大文字対応後は `4A6a` が `Jj` になる条件も保存する。Coctra は入口に関連づけた SPG の要求ノード、Rust と C++ は `acceptance.json` を用いる。保存内容と対応するネイティブ実行を採点し、Coctra では `verify` の実行結果も確認する。SPG のファイル条件は UTF-8 文字列を用いるため、単独の `0xff` などを含む出力は独立採点で確認する。 [保存できるファイル条件](NODES.md)

## 独立採点と判定条件

`benchmarks/hex_decode.py` は 24 ケースで終了コード、出力のバイト列、入力と既存出力の保全、一時ファイルの残存、標準出力を確認する。8 MiB の境界を含む。性能は、初期版と変更後の両方で有効な 4,000,000 バイトの入力を使い、独立した 7 回の起動の中央値を記録する。ファイルの準備と採点は計測区間の外に置く。

```sh
python3 benchmarks/hex_decode.py ./decoder --stage initial
python3 benchmarks/hex_decode.py ./decoder --stage change
python3 benchmarks/hex_decode.py ./decoder --stage repair
```

```sh
cargo build --release --locked
python3 benchmarks/tsv_compare.py --task hex-decode --agent codex --model "$COCTRA_BENCH_MODEL"
python3 benchmarks/tsv_compare.py --task hex-decode --agent claude --model "$COCTRA_CLAUDE_MODEL"
```

方式の比較には TSV で定めた反復数、機能・安全性・性能の同等性、開発上の改善の条件を適用する。各段階の上限は 180 秒、入出力合計の判定予算は 350,000 トークン。 [比較の共通条件](TSV_BENCHMARK.md#事前に定める判定条件)

## 構造操作での再現

MCP で初期版を構築し、新しい接続で大文字の分岐と受け入れ条件を加えた。混入させた上限値の故障を再現し、別の接続で上限ノード一つを復旧した。三段階とも独立採点 24 ケースに合格し、保存済みの `verify` は初期版の 3 条件、変更・復旧版の 4 条件すべてに合格した。操作を JSON Lines でも再生できる。 [操作記録](../examples/hex.jsonl)

```sh
repo="$PWD"
hex_demo="$(mktemp -d)"
(
  cd "$hex_demo" || exit 1
  "$repo/target/release/coctra" session decoder.spg.json < "$repo/examples/hex.jsonl"
  python3 "$repo/benchmarks/hex_decode.py" ./initial --stage initial
  python3 "$repo/benchmarks/hex_decode.py" ./change --stage change
  python3 "$repo/benchmarks/hex_decode.py" ./repair --stage repair
)
```

## Codex の試走

macOS arm64 の Codex CLI 0.171.0-alpha.13、`gpt-6.2-sol`、Coctra `f8cfaba` で Coctra 方式を 2 回試走した。最初の試行は新規構築で時間切れとなり、操作イベントとトークン使用量を観測できなかった。2 回目は三つの独立したセッションすべてで MCP の編集を確定し、独立採点 24 ケースと保存した条件に合格した。途中の成果物のハッシュは各引き継ぎで一致した。復旧前の故障を再現でき、採点した仕様変更と復旧で回帰は 0 件だった。

| 段階 | MCP 呼び出し | 入力 / 出力トークン | 開発秒 | ネイティブ ms | SPG の追加 / 削除 / 更新 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 新規構築 | 8 | 160,981 / 1,746 | 48.08 | 10.90 | 138 / 0 / 0 |
| 仕様変更 | 11 | 190,510 / 1,149 | 40.02 | 11.70 | 17 / 0 / 3 |
| 復旧 | 12 | 220,233 / 869 | 52.40 | 12.00 | 1 / 0 / 1 |

仕様変更では `subtree_limit: 150` に `invalid_subtree_limit` が返り、128 を指定して回復した。復旧ではグラフ照会が 5 回あり、確定の前後で `verify` を呼んだ。試走は Coctra 方式のみで、方式間の判定は `insufficient_completed_trials`。
