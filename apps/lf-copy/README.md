# lf-copy
<!-- authority: agent -->

ファイルの CRLF を LF に変換して別のファイルに保存する。単独の CR、既存の LF、その他のバイトは維持する。1 GiBまでの通常ファイルを読み、128 KiBの読み取り窓と最大256 KiBの書き出し用バッファを使う。CRLF が窓の境界をまたいでも変換する。

```sh
lf-copy input.txt output.txt
lf-copy --encoding utf8 input.txt output.txt
lf-copy --help
```

既定の `--encoding bytes` は任意のバイト列を処理する。`--encoding utf8` は変更前の入力を検査し、不正なバイトや途中で終わった文字を検出したときは既存の出力を保持する。 [共通のUTF-8判定](../../mizume/stdlib/README.md#utf8)

最後まで読み取りと書き出しが成功したら、出力先を同じディレクトリ内の一時ファイルから置換する。入力と出力に同じパスを指定した場合も、読み取った元の内容から結果を作ってから置換する。読み取り、出力上限、書き込み、置換が失敗すれば既存の出力を保持する。

| 終了値 | 意味 |
| --- | --- |
| 0 | 変換を完了したか、ヘルプを表示した |
| 64 | 引数の形式が不正 |
| 65 | 読み取りまたは書き出しの上限を超えたか、UTF-8 モードで不正な入力を検出した |
| 66 | バッファを確保できなかった |
| 74 | ファイルの読み取り、書き出しまたは置換に失敗した |

変換の成否は終了値で返す。`--help` は標準出力、引数の誤りは標準エラーに使用法を返す。

約64 MiBの試験では、macOS arm64でMizumeの生成版が約126 ms、同じ容量と置換方法を使うRust対照が約122 msだった。すべての試行で出力のハッシュが一致し、Mizume版の最大常駐メモリの中央値は4 MiBと64 MiBで約1.55 MiBだった。 [試行、対照と制約](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/file-transform/lf-copy.json)

入力をそのまま出す区間の一括コピーでは、約64 MiBの長い行でCPU時間の中央値が70 msから30 msになった。短い行では72 msから73 ms、改行が密な入力では両版とも約90 msだった。Mizume の逐次生成版と同じコンポーネントを使い、すべての出力ハッシュを照合した。 [入力別のCPU時間と経過時間](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/file-transform/identity-copy.json)

旧版の公開入口と入出力引数のIDを保ったままUTF-8モードを追加した。使用法を知らせる2件を改訂し、既存と追加を合わせて11件の保存条件を照合した。 [変更を検証する試験](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/benchmarks/files/test_lf_copy.py)

変換と検査の構造を組み合わせると、UTF-8モード付きのコンポーネントは108ノードから78ノードになった。入力を一度読みながら同じループで処理し、約64 MiBの正常入力と終端付近で失敗する入力で、既存の方式と同じファイル結果を得た。 [構造数と実行時間](https://github.com/rvo-jp/Mizume/blob/f7d8dbcb28c81b057e43c4e2ff7dbc42ab8c4724/docs/measurements/file-transform/validation-composition.json)

`INPUT` に `-` を指定すると標準入力から変換できる。`OUTPUT` に `-` を指定する場合は、入力の読み取りと検査が完了してから結果を標準出力へ送る。`lf-copy --encoding utf8 - -` は、UTF-8の不正を拒否し、正常な結果だけを次のプロセスへ渡す。`printf 'a\r\nb\r\n' | lf-copy - output.txt` でLFのファイルを作る。途中でUTF-8の不正が見つかった場合は、既存の出力を保持する。

## ビルド

[開発版をビルド](../../README.md#開発版の取得とビルド)し、リポジトリのルートで実行する。発行前に終了値、出力ファイル、標準出力、標準エラーの保存条件を照合する。

```sh
work="$(mktemp -d)"
cargo xtask app build lf-copy "$work/bin"
(
  cd "$work/bin"
  printf 'first\r\nsecond\r\n' > before.txt
  ./lf-copy before.txt after.txt
)
```

[変換規則と保存条件](copy.component.json)・[処理系の意味論](../../docs/reference/DESIGN.md#読みながら別のファイルに書き出す)
