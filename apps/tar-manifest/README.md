# tar-manifest
<!-- authority: agent -->

Gitで作った非圧縮のUSTARから、メンバーのパス・種別・モード・サイズを調べる。512バイトのヘッダーと終端を検査し、同じファイルの位置指定読取りでペイロードを飛ばす。検査と入力のクローズが完了したときに、一覧を名前付きの宛先に配置する。

```sh
tar-manifest mizume-0.3.0-source.tar manifest.tsv
```

入力とは別の宛先を指定する。入力と同じファイルへの置換は、リンクを経由した別名も含め、終了値65と `output_input_alias` で拒否する。入力と宛先の名前は処理中に安定させる。 [入力の保護](../../docs/PROTOCOL.md#入力への上書きを拒否する)

一覧はアーカイブ順のタブ区切り。各行は種別、モード、サイズ、パスの順で、モードとサイズは十進数。種別 `0` は通常ファイル、`2` はシンボリックリンク、`5` はディレクトリ。シンボリックリンクはサイズ0で、リンク自身の種別・モード・パスを記録する。パスは印字可能なASCIIで、USTARの `prefix` を連結し、ディレクトリの末尾のスラッシュ一つを省く。先頭にGitの40桁または64桁のコミットIDを含むPAXコメントがある場合は、最初に `commit` とIDの行を出す。 [Gitのtar形式](https://git-scm.com/docs/git-archive)・[tarのヘッダー](https://man.freebsd.org/cgi/man.cgi?query=tar&sektion=5)

入力は1 GiB、一覧は8,192件、同じ入力から実際に読む量は累計5 MiBまで。終端は2ブロック以上、全体16 KiB以下のゼロ埋めを検査する。形式不正では終了値65と `invalid_source_tar` を標準エラーへ返し、以前の一覧を維持する。入出力エラーは74、メモリ確保の失敗は66。検査対象はヘッダー、指定されたペイロードの範囲とアーカイブ終端。配布物全体のバイト一致は公開SHA-256で確かめる。 [配布物の照合](../../docs/RELEASE.md#v030-の公開記録)

## 確認した入力

GitHubのv0.6.0ソース添付をSHA-256で照合してから展開したtarでは、2,340件の一覧が独立したtar読取りと一致した。macOS arm64とDebian arm64で、同一パス、親ディレクトリの別名、入出力のシンボリックリンク、ハードリンクを指定した五通りで元のtarを保持した。 [照合に使った添付](https://github.com/rvo-jp/Mizume/releases/tag/v0.6.0)

## ビルド

[開発版](../../README.md#開発版の取得とビルド)をリポジトリのルートでビルドし、次を実行する。

```sh
repo="$PWD"
work="$(mktemp -d)"
cp "$repo/apps/tar-manifest/manifest.component.json" "$repo/stdlib/source_tar.spg.json" "$work/"
(
  set -eu
  cd "$work"
  "$repo/target/release/mizume" call manifest.spg.json deliver \
    '{"revision":0,"edits":[{"op":"assemble_component","component":"manifest.component.json"}],"output":"tar-manifest","receipt":"summary"}'
  printf '%s\n' "$work/tar-manifest"
)
```
