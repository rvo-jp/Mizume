# tree-content-audit
<!-- authority: agent -->

承認済みの一覧にあるファイルを、利用者が展開したディレクトリから読み、サイズとSHA-256を照合する研究版。承認したルートから相対名で開く。ファイルとルートの記述子を閉じた後、全件合格した場合だけ標準出力にTSV一行を返す。macOSとGNU/Linuxのarm64を対象とする。

入力ルートと名前は実行中に安定させる。検査は一覧に載った通常ファイルの読み取ったバイトを対象とする。未掲載のファイル、所有者、モード、同一時点における全ツリーの状態は判定範囲外。名前はファイルシステムの照合規則に従う。名前を別の工程で開き直す利用者は、その工程で読む版も固定する。

## 準備と発行

作業ディレクトリを作り、承認済みのCアダプターをアーカイブにする。Macの検証ではApple Clangと `libtool -static -D`、Debian 13の検証ではGCC 14.2と `ar crD` を使用した。アーカイブ名を検査されたSHA-256に合わせ、SPGに保存した対象別の値に照合して発行する。

```sh
work=$(mktemp -d)
mkdir "$work/archives"
input=benchmarks/files/rooted_release/rooted_input.c
cc -std=c17 -O2 -Wall -Wextra -Werror -c "$input" -o "$work/rooted-input.o"
case $(uname -s) in
  Darwin) xcrun libtool -static -D -o "$work/rooted.a" "$work/rooted-input.o" ;;
  Linux) ar crD "$work/rooted.a" "$work/rooted-input.o" ;;
esac
digest=$(shasum -a 256 "$work/rooted.a" | cut -d' ' -f1)
cp "$work/rooted.a" "$work/archives/$digest.a"
MIZUME_NATIVE_ARCHIVES="$work/archives" python3 tools/build_application.py tree-content-audit \
  --mizume "$mizume" --directory "$work/bin"
```

コンパイラの版や対象が変わるとアーカイブの内容も変わり得る。SPGにないアーカイブは発行時に拒否する。変更する場合は、新しい版を確認してから、対象別の承認を構造操作で更新する。

次の例はCMake 3.31.9のソース添付から `Help/` の一覧を作成する。原本側の既知のSHA-256を指定する。返された一覧のSHA-256を、日常の照会で使う承認値として受け渡す。 [CMake 3.31.9の公開原本とチェックサム](https://github.com/Kitware/CMake/releases/tag/v3.31.9)

```sh
python3 -m benchmarks.files.rooted_release.prepare "$source_archive" \
  5d4fdec04247ca8a8e8f63692f0d0f1e9d6d082a2bdd008dff8ab3ba7215aa83 \
  cmake-3.31.9/Help "$work/help.tsv"
"$work/bin/tree-content-audit" "$deployed_help" "$work/help.tsv" \
  a036163efdffea7aeb7c6ac212465fd2399ba98ad99ce12cd514829f26ebb1d8
```

## 一覧と結果

先頭行は `tree-v1` と原本のSHA-256を一つのタブで区切る。続く各行は内容SHA-256、十進長、相対名をタブで区切る。すべての行をLFで終える。相対名はバイト順で一意に並べ、バックスラッシュを除くASCIIの表示文字を使う。空の要素、`.`、`..`、絶対名を拒否する。空白はそのまま扱う。一覧には1 MiB、4,096件までを保持する。各ファイルは128 KiBまで、終端確認を含むファイルの読取り予算は32 MiB。投影器は圧縮原本32 MiB、生成時に読んだ展開バイト128 MiB、35,000メンバーまでを扱う。

出力は `tree-audit`、版 `1`、原本と一覧のSHA-256、件数、照合したファイルの総バイト数の順。形式違反と内容違いは65、引数のSHA-256形式違反は64、読取りや出力の失敗は74。照合失敗の際には、成功のTSVを出さず、照合済み件数を標準エラーに出す。原本のSHA-256は承認済み一覧から転記する。実行時に原本は不要。

ルートの下でシンボリックリンクを辿らず、開いた記述子で通常ファイル・同じデバイス・リンク数1・期待長を確認する。その記述子から読み、EOFとSHA-256を検査する。Linuxではマウント越えも制限する。macOSはルートと末端のデバイスを照合する。特殊ファイルの通常読取りは拒否するが、型を確認するためのopenは先に行う。現行の静的な読取り予算は一覧にかかり、動的な葉の予算とOSへのアクセス制約は承認したC境界が担う。 [Linuxの相対解決](https://man7.org/linux/man-pages/man2/openat2.2.html)・[Appleの相対解決](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/man/man2/open.2)

独立検査では、システム `tar` が展開したファイルごとのサイズとSHA-256から、Pythonで作った一覧を再構成する。 `python3 -m benchmarks.files.rooted_release.verify "$binary" "$source_archives"` で実二版と境界条件を確認できる。 `--compare-with` には `benchmarks/files/rooted_release/control/Cargo.toml` を `cargo build --release --locked` でビルドしたRust実装を指定できる。

## 名前付きの報告を保存する

承認した本体の成功時だけ、別のディレクトリに報告を確定する。

```sh
python3 -m benchmarks.files.rooted_release.report "$work/bin/tree-content-audit" \
  "$deployed_help" "$work/help.tsv" \
  a036163efdffea7aeb7c6ac212465fd2399ba98ad99ce12cd514829f26ebb1d8 \
  "$report_directory/result.tsv"
```

補助コマンドは出力親の祖先をディレクトリ記述子から調べ、入力ルートの内側を拒否する。既存の通常ファイルは同じ出力親の記述子上で一時ファイルを作り、書込みとクローズを終えた後のみ置換する。チェックリストや本体と同じ実体、出力先のシンボリックリンクも拒否する。入力・一覧・出力親の名前空間を安定させ、入力の部分木を別の位置でも参照できるマウント別名がない環境で実行する。成功した置換が報告の確定点。以後のディレクトリ記述子の後始末は発行結果を変えない。ファイル名指定が不要なら、標準出力の本体だけが必要。
