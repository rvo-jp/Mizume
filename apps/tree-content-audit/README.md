# tree-content-audit
<!-- authority: agent -->

承認済みの一覧にあるファイルを、利用者が展開したディレクトリから読み、サイズとSHA-256を照合する開発版のCLI。承認したルートから相対名で開く。ファイルとルートの記述子を閉じた後、全件合格した場合だけ標準出力にTSV一行を返す。macOSとGNU/Linuxのarm64を対象とする。

入力ルートと名前は実行中に安定させる。検査は一覧に載った通常ファイルの読み取ったバイトを対象とする。未掲載のファイル、所有者、モード、同一時点における全ツリーの状態は判定範囲外。名前はファイルシステムの照合規則に従う。名前を別の工程で開き直す利用者は、その工程で読む版も固定する。

## 準備と発行

新しい相対読取りを含む開発版の処理系から発行する。OSごとの相対解決は処理系から生成した実行ファイルに含まれる。

```sh
work=$(mktemp -d)
cargo xtask app build tree-content-audit "$work/bin"
```

次の例はCMake 3.31.9のソース添付から `Help/` の一覧を作成する。原本側の既知のSHA-256を指定する。返された一覧のSHA-256を、日常の照会で使う承認値として受け渡す。 [CMake 3.31.9の公開原本とチェックサム](https://github.com/Kitware/CMake/releases/tag/v3.31.9)

```sh
cargo xtask app prepare-tree "$source_archive" \
  5d4fdec04247ca8a8e8f63692f0d0f1e9d6d082a2bdd008dff8ab3ba7215aa83 \
  cmake-3.31.9/Help "$work/help.tsv"
"$work/bin/tree-content-audit" "$deployed_help" "$work/help.tsv" \
  a036163efdffea7aeb7c6ac212465fd2399ba98ad99ce12cd514829f26ebb1d8
```

## 一覧と結果

先頭行は `tree-v1` と原本のSHA-256を一つのタブで区切る。続く各行は内容SHA-256、十進長、相対名をタブで区切る。すべての行をLFで終える。相対名はバイト順で一意に並べ、バックスラッシュを除くASCIIの表示文字を使う。空の要素、`.`、`..`、絶対名を拒否する。空白はそのまま扱う。一覧には1 MiB、4,096件までを保持する。既定では各ファイル128 KiBまで。終端確認を含む根全体の読取り予算は32 MiB。投影器は圧縮原本32 MiB、生成時に読んだ展開バイト128 MiB、35,000メンバーまでを扱う。

出力は `tree-audit`、版 `1`、原本と一覧のSHA-256、件数、照合したファイルの総バイト数の順。形式違反と内容違いは65、引数のSHA-256形式違反は64、読取りや出力の失敗は74。一覧・予算・内容の違反では照合済み件数を標準エラーに出す。範囲を最後まで読み取れない場合は終了値74で直ちに終了する。原本のSHA-256は承認済み一覧から転記する。実行時に原本は不要。

ルートの下でシンボリックリンクを辿らず、開いた記述子で通常ファイル・同じデバイス・リンク数1・期待長を確認する。その記述子から読み、EOFとSHA-256を検査する。Linuxではマウント越えも制限する。macOSはルートと末端のデバイスを照合する。特殊ファイルの通常読取りは拒否するが、型を確認するためのopenは先に行う。保存した作用条件は一覧の通常読取りと、第一引数に由来する根の相対読取りを許可する。一覧と根に異なる読取り予算を保存する。 [言語の作用と予算](../../docs/reference/FILE_IO.md#指定された根から相対名で読む) [Linuxの相対解決](https://man7.org/linux/man-pages/man2/openat2.2.html)・[Appleの相対解決](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/man/man2/open.2)

独立検査では、システム `tar` が展開したファイルごとのサイズとSHA-256から一覧を再構成する。 [二版を使った再現手順](https://github.com/rvo-jp/Mizume/tree/3af656d72d8c043135c786bbfb532191e881943a/benchmarks/files/rooted_release)

## 名前付きの報告を保存する

承認した本体の成功時だけ、別のディレクトリに報告を確定する。

```sh
cargo xtask app report-tree "$work/bin/tree-content-audit" \
  "$deployed_help" "$work/help.tsv" \
  a036163efdffea7aeb7c6ac212465fd2399ba98ad99ce12cd514829f26ebb1d8 \
  "$report_directory/result.tsv"
```

補助コマンドは出力親の祖先をディレクトリ記述子から調べ、入力ルートの内側を拒否する。既存の通常ファイルは同じ出力親の記述子上で一時ファイルを作り、書込みとクローズを終えた後のみ置換する。チェックリストや本体と同じ実体、出力先のシンボリックリンクも拒否する。入力・一覧・出力親の名前空間を安定させ、入力の部分木を別の位置でも参照できるマウント別名がない環境で実行する。成功した置換が報告の確定点。以後のディレクトリ記述子の後始末は発行結果を変えない。ファイル名指定が不要なら、標準出力の本体だけが必要。

## 大きなファイルを含む配布物の照合

| プロファイル | ファイルごとの上限 | 根全体の読取り予算 |
| --- | ---: | ---: |
| `compact`（既定） | 128 KiB | 32 MiB |
| `large` | 16 MiB | 32 MiB |
| `archive` | 根の残予算に収まる長さ | 64 MiB |

128 KiBを超えるファイルは、根から一度開いた記述子から最大64 KiBずつ読み、一つのハッシュ状態へ順番に渡す。終端では同じ記述子の長さ、EOF、クローズを確認する。内容とファイルごとのEOF確認が残予算に収まることを、そのファイルを開く前に判定する。プロファイルは準備・照合・報告に同じ値を使い、一覧・報告は共通の形式を使う。 [ディレクトリの予算](../../docs/reference/FILE_IO.md#指定された根から相対名で読む)・[相対範囲読取り](../../docs/reference/FILE_IO.md#同じファイルから指定範囲を読む)

一覧の承認値を取得した後、標準出力で結果を読むか、名前付きの報告を確定できる。

```sh
cargo xtask app prepare-tree --profile archive \
  "$source_archive" "$approved_archive_sha256" "$archive_prefix" "$work/archive.tsv"
"$work/bin/tree-content-audit" --profile archive \
  "$deployed_root" "$work/archive.tsv" "$approved_manifest_sha256"
cargo xtask app report-tree --profile archive "$work/bin/tree-content-audit" \
  "$deployed_root" "$work/archive.tsv" "$approved_manifest_sha256" "$report_directory/result.tsv"
```
