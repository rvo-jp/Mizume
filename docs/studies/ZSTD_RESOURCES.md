# Zstandard の展開コンテキストを範囲内で使う

Zstandard の展開コンテキストを一回取得し、二つのフレームを順に展開してから解放する C 公開入口を作った。取得、借用、解放を上流の `ZSTD_createDCtx`、`ZSTD_decompressDCtx`、`ZSTD_freeDCtx` に対応付ける。SPG の利用側は取得失敗時の挙動と、同じコンテキストを使う範囲を指定する。非ヌルの確認、ハンドルの転送、解放の挿入は処理系が担当する。 [使い方と保証の範囲](../PROTOCOL.md#c-の資源を範囲内で使う)・[v1.5.7 の公開宣言](https://github.com/meta/zstd/blob/f8745da6ff1ad1e7bab384bd1f9d742439278e99/lib/zstd.h#L295-L315)

## 二版の発行

v1.5.5 と v1.5.7 を固定し、上流の通常の展開関数で独立に期待値を確認した。異なる入力と容量の組は 13 件。両方通る 6 件、先頭だけ失敗する 2 件、後続だけ失敗する 3 件、両方失敗する 2 件を含む。発行時に、直接呼ぶ例と実際の C 公開入口から呼ぶ例を合わせて各版 26 件確認した。生成した C インポート宣言は当該版の上流ヘッダーと合わせて C17 と C++17 で検査した。 [v1.5.5](https://github.com/meta/zstd/releases/tag/v1.5.5)・[v1.5.7](https://github.com/meta/zstd/releases/tag/v1.5.7)・[発行結果](../measurements/zstd-resources.json)

依存更新では、取得・借用・解放に共通する資源のアーカイブを一つ変更した。エラー判定だけを行う `ZSTD_isError` は別の宣言なので、同じ発行にその版更新も含めた。旧版の 26 件はすべて合格し、独立の利用側では、Rust の `Drop`、C++ の `unique_ptr`、Mizume の各版が同じ 13 件に合格した。Rust・C++ の初期実装と既存のラッパーを使う場合の費用は、採用の比較で別途測る。 [Rust の外部資源の解放](https://doc.rust-lang.org/nomicon/ffi.html#destructors)・[C++ の所有ポインタ](https://github.com/cplusplus/draft/blob/main/source/memory.tex)

資源と独立したエラー判定を同じ `native_archive` に結び付けると、アーカイブ更新は 2 編集から 1 編集、MCP 要求は 868 バイトから 589 バイトになった。公開・保持例・利用側の結果は同じだった。二つの C 関数の振る舞いがともに変わる別の試験では、共有した依存を更新すると旧例が両方とも回帰を検出し、それぞれの変更経路がその依存の ID を示した。 [版共有の再実測](../measurements/zstd-shared-archive.json)・[依存更新の回帰試験](../../benchmarks/native/test_native_archive.py)

macOS arm64 で `update_native_archive` に切り替えると、v1.5.7 の `zstd.h` とその付随ヘッダーから、取得・展開・解放・エラー判定の4シンボルを Kernel が一括照合した。同じ一編集で発行し、旧版の26件を再検証した。独立の13件は Mizume・Rust・C++ で一致した。新版のヘッダーを単独で置いた試行では、必要な `zstd_errors.h` が見つからず確定前に拒否された。 [検査付き発行の記録](../measurements/zstd-checked-archive-update.json)・[依存更新の操作](../PROTOCOL.md#外部アーカイブの版を固定する)

## 解放順と故障

別の外部ライブラリで、二重に取得したハンドルを内側から解放する順序と、通常値・エラー値の両方を返す場合の解放を記録した。ヌルを返す取得には、解放もハンドルの貸し出しも発生しなかった。閉じた範囲の外で借用する編集、取得失敗のブロックで借用する編集、借用先だけ違うアーカイブに変える編集は確定前に拒否された。 [資源と解放順の回帰試験](../../benchmarks/native/test_native_archive.py)

## GNU/Linux での再発行

Debian 13 aarch64 で両版を ELF 用にビルドし、上流ヘッダーから C の利用宣言を作った。資源の取得・借用・解放とエラー判定は同じアーカイブを参照し、v1.5.7 への移行はその参照を一件更新して発行できた。各版で26件の保存条件を検証し、Mizume・Rust・C++ の公開入口は同じ13件に合格した。 [GNU/Linux の発行と採点](../measurements/zstd-resources-linux.json)

## 再現

macOS arm64 または GNU/Linux aarch64 で、上記のタグを取得したローカルの Zstandard リポジトリを指定する。

```sh
cargo build --release --locked
python3 -m benchmarks.compatibility.zstd_resources /path/to/zstd
python3 -m benchmarks.compatibility.zstd_resources /path/to/zstd --shared-archive
python3 -m benchmarks.compatibility.zstd_resources /path/to/zstd --shared-archive --from-header
python3 -m benchmarks.compatibility.zstd_resources /path/to/zstd --shared-archive --from-header --check-update-header
```
