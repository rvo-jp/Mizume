# Mizume 標準ライブラリ

標準ライブラリの最初のモジュールは [delimited](delimited.spg.json)。Mizume の関数とレコードで、CSV および同じ引用規則を持つタブ区切り形式の列数と引用、UTF-8 を検査する。公開関数はファイルを開かず、実行環境の入出力から独立した状態更新として使う。

| 関数 | 型と役割 |
| --- | --- |
| `initial` | 新しい `delimited_state` を返す |
| `step_csv`、`step_tsv` | 状態と0〜255のバイトを受け取り、同じ型の状態を返す |
| `has_error` | これまでに内容の誤りが確定していれば `true` を返す |
| `error_kind` | 公開レポートから型付きの診断の種類を返す |
| `finish` | 最終結果 `delimited_report` を返す。走査中に誤りが確定していなければ EOF を適用する |

`delimited_state` は区間をまたいで渡し、`initial` と各更新が返した値をそのまま次に使う。この型のフィールドは所有モジュール内で操作する。引用中かどうか、現在の列数、CRLF と UTF-8 の途中状態を保持する。先頭の UTF-8 BOM はレコードに含めず、位置は元の入力のバイト数で数える。`delimited_report` は `records`、`columns`、`error`、`error_byte` を持つ。件数・列数・位置には `size` を使う。`error` の数値は同じ公開仕様を維持する。種類の判定や表示には、列挙型を返す `error_kind` を使える。名前とコードの対応は標準モジュールの `delimited_diagnostic` 宣言が定める。UTF-8 の遷移表は、既存の UTF-8 研究で使ったバイト範囲から計数処理を省き、同じ遷移を生むバイトをまとめて構成した。 [UTF-8 のバイト文法](https://www.rfc-editor.org/rfc/rfc3629#section-4)・[遷移表を使った研究](../docs/studies/UTF8_REPORT.md#構築と診断の改訂)

同じ名前のモジュールを利用するには `import_module` にスナップショットのファイル名、モジュール名、SHA-256 を指定する。公開された関数とその型は取り込み先の ID で参照する。版を上げる際は旧版と新版をハッシュで固定し、`update_module` で利用先の公開 ID を引き継ぐ。ライブラリの正本はこのディレクトリの SPG、アプリ側の依存指定は固定したハッシュを含む構造操作に記録する。 [取り込みの仕様](../docs/PROTOCOL.md#別の-spg-からモジュールを取り込む)・[利用例](../apps/delimited-check/README.md)

同じモジュールをファイルの逐次走査と、C から借りたバイト列を走査する別のプログラムで使う。状態のフィールド配置を変更する改訂でも公開型と関数の ID を引き継ぎ、両方の観測例を照合した。解析状態の更新には、変わる項目だけを指定する [部分更新](../docs/studies/DELIMITED_RECORD_UPDATE.md) を使う。後者はファイルや実行入口を持たず、C 互換の公開関数が完了したレコード数を返す。 [二つの利用形態の検査](../benchmarks/files/test_delimited_check.py)

CLIの形式診断を列挙型に移すと、アプリは162ノードから108ノード、標準モジュールは426ノードから447ノードになった。既存の数値レポートを読むアプリは編集せず、版更新だけで八つの発行条件を通過した。正常な32 MiB入力の中央値は約207 msで同程度だった。 [比較データ](../docs/measurements/delimited-check/named-diagnostics/results.json)
