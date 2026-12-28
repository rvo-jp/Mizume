<!-- authority: agent -->
# SPG ノード

ノードは `kind` を持つ構造データ。式や文の各包含ノードを置く位置は一つ。例えば `x + x` は二つの `read` ノードから同じ変数 ID を参照する。関数の呼び出し先や要求の対象 ID も共有できる。 [保存形式と ID](SNAPSHOTS.md#保存する内容とノードの同一性)

`describe {}` はノード一覧、`describe {"kind":"call"}` は特定のノード、`describe {"tool":"apply"}` は一括編集の入力を返す。種類とフィールドは処理系が受け取る型から生成する。入れ子の一項目は `field` で照会できる。参照先の本文は `describe {"reference":"FILE_FOLDS.md#固定幅のブロックを借りる"}` のように取得する。 [項目単位の照会](AGENT_TOOLS.md#ノードと編集の項目を調べる)

## 式と局所状態

- 数値、評価順、変数、呼び出しと型は [初期意味論](DESIGN.md#初期意味論) を参照。 [値を返す分岐](DESIGN.md#値を返す分岐)・[整数の商と余り](DESIGN.md#整数の商と余り)
- 所有する値の表現は [レコード](DESIGN.md#レコード型とフィールドの同一性)・[列挙型](DESIGN.md#列挙型と表示名)・[直和型](DESIGN.md#直和型と全分岐の検査)・[バイナリ形式の版](DESIGN.md#版を持つバイナリレコードを読む更新する) を参照。
- `buffer_view`、`borrows_from`、`array_borrow` は [メモリと資源の範囲](MEMORY.md) を参照。

## 範囲を指定した反復

`for_range` の終端、評価順と `next` は [範囲付きの反復](DESIGN.md#回数を範囲で指定する反復) を参照。

## バイト列とファイル

- バッファ、ビューと読取り・書込み操作は [借りたバイト列の操作](MEMORY.md#借りたバイト列の操作) を参照。
- ファイルの取得、範囲、ストリームと失敗の扱いは [入出力の意味論](FILE_IO.md) を参照。
- `fold_file` と `with_line_index` は [バイト・ブロックの畳み込み](FILE_FOLDS.md)・[行の処理と索引](FILE_RECORDS.md) を参照。`fold_line_pair` は [二入力の行を比較・統合する](FILE_PAIRS.md) を参照。
- `with_artifact` と `build_artifact` は [ファイル成果物の組み立てと発行](FILE_PUBLICATION.md) を参照。

## 外部の C 宣言と資源

`c_export`、`c_import`、`with_c_resource` は [ABI と借用・解放](C_INTEROP.md) を参照。`native_archive` は [外部アーカイブの版指定](NATIVE_LINKS.md#外部アーカイブの版を固定する) で扱う。ヘッダーや既存ライブラリとの照合は [外部の C 宣言と検査](C_CONTRACTS.md) にある。

## 実行入口と要求

- `command_line`、実行例の引数と標準入出力は [入口の宣言と実行条件](FILE_IO.md)・[CLI の保存例](SESSION.md#基本操作) を参照。
- 関数の引数、戻り値、出力バッファは [公開関数の保存例](VERIFICATION.md) を参照。全入力で保つ条件は [戻り値の契約](RESULT_CONTRACTS.md)、実行経路と上限は [ファイル作用と読み取り予算](FILE_POLICY.md) にある。
- `delegation`、`parameter_flow`、`forbid_calls` は [公開境界と呼び出しの編集](EDITING.md)・[条件分岐の補完](COMPLETION.md#保存例から条件分岐を組み立てる)・[C のバイト処理の委譲](C_CONTRACTS.md#c-ヘッダーからバイト処理の公開入口を作る) を参照。
