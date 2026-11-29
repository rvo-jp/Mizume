# Mizume 標準ライブラリ

標準ライブラリの最初のモジュールは [delimited](delimited.spg.json)。Mizume の関数とレコードで、CSV および同じ引用規則を持つタブ区切り形式の列数と引用、UTF-8 を検査する。公開関数はファイルを開かず、実行環境の入出力から独立した状態更新として使う。

| 関数 | 型と役割 |
| --- | --- |
| `initial` | 新しい `delimited_state` を返す |
| `step_csv`、`step_tsv` | 状態と0〜255のバイトを受け取り、同じ型の状態を返す |
| `has_error` | これまでに内容の誤りが確定していれば `true` を返す |
| `finish` | 最終結果 `delimited_report` を返す。走査中に誤りが確定していなければ EOF を適用する |

`delimited_state` は区間をまたいで渡し、`initial` と各更新が返した値をそのまま次に使う。引用中かどうか、現在の列数、CRLF と UTF-8 の途中状態を保持する。先頭の UTF-8 BOM はレコードに含めず、位置は元の入力のバイト数で数える。`delimited_report` は `records`、`columns`、`error`、`error_byte` を持つ。件数・列数・位置には `size` を使う。エラーの0は正常、1は非引用欄の引用符、2は閉じ引用符後の不正なバイト、3は単独の CR、4は閉じていない引用、5は列数の不一致、6は NUL、7は不正な UTF-8。UTF-8 の遷移表は、既存の UTF-8 研究で使ったバイト範囲から計数処理を省き、同じ遷移を生むバイトをまとめて構成した。 [UTF-8 のバイト文法](https://www.rfc-editor.org/rfc/rfc3629#section-4)・[遷移表を使った研究](../docs/studies/UTF8_REPORT.md#構築と診断の改訂)

同じ名前のモジュールを利用するには `import_module` にスナップショットのファイル名、モジュール名、SHA-256 を指定する。公開された関数とその型は取り込み先の ID で参照する。ライブラリの正本はこのディレクトリの SPG、アプリ側の依存指定は固定したハッシュを含む構造操作に記録する。 [取り込みの仕様](../docs/PROTOCOL.md#別の-spg-からモジュールを取り込む)・[利用例](../apps/delimited-check/README.md)

同じモジュールをファイルの逐次走査と、C から借りたバイト列を走査する別のプログラムで使う。後者はファイルや実行入口を持たず、C 互換の公開関数が完了したレコード数を返す。 [二つの利用形態の検査](../benchmarks/files/test_delimited_check.py)
