# 同じ ABI の新しい公開入口に異なる契約を付ける

cJSON 1.5.0 は、オブジェクトのキーを大文字・小文字を区別して並べる `cJSONUtils_SortObjectCaseSensitive` を追加した。従来の `cJSONUtils_SortObject` と同じ引数と戻り値を持つ。1.5.0 と1.7.8の実装では、部分列を統合する比較で大文字・小文字の区別が失われた。1.7.9の修正は、統合にも二つの入口が指定した比較方針を使う。 [API の追加](https://github.com/DaveGamble/cJSON/pull/159)・[比較方針の修正](https://github.com/DaveGamble/cJSON/pull/317)・[修正版の公開](https://github.com/DaveGamble/cJSON/releases/tag/v1.7.9)

## 四つの配布ソースの比較

1.4.7、1.5.0、1.7.8、1.7.9の公開タグからビルドした。共通の C アダプターは、1〜4個の重複しない ASCII 文字からオブジェクトのキーを作り、ソート後の並びを返す。大文字・小文字を除くと同じになるキーの順序は評価範囲から除いた。期待するキー列は、各モードの比較規則から独立に計算した。

| cJSON | 大文字・小文字を区別しない入口 | 区別する入口 |
| --- | ---: | ---: |
| 1.4.7 | 8/8 | 追加前 |
| 1.5.0 | 8/8 | 2/8 |
| 1.7.8 | 8/8 | 2/8 |
| 1.7.9 | 8/8 | 8/8 |

たとえば入力順 `baZ` に対して、従来の入口は全版で `abZ` を返した。区別する入口は1.5.0と1.7.8で `abZ`、1.7.9で `Zab` を返した。 [全条件の結果](../measurements/cjson-sort-release.json)

## 追加時と後続の発行で検査する

Mizume で、既存の入口を発行するモジュールを検査対象にした。8件の入力と二つの比較規則による期待値を用意し、1.4.7では既存の入口だけを確認した。新しい入口で CaseSensitive の実装を直接呼ぶ場合、Kernel は同じモジュールから入口を見つけ、ビューの宣言を要求した。大文字・小文字を区別するビューを明示しても、1.5.0と1.7.8は実行時に拒否された。1.7.9は16件に合格し、その発行で得た承認条件を次に使うと1.7.8への切り戻しも拒否された。

従来の入口へ単純に委譲する候補では、既存のビューが自動で継承され、検査16件を通過した。発行担当が新しい入口には CaseSensitive のビューを使うと指定すると、同じ候補は拒否された。**新しい振る舞いを要求する入口では、候補の委譲関係とは独立に、期待する契約を指定する必要がある。** 修正版の発行後に、同じ動作を残すための別名を追加する対照では、既に承認した CaseSensitive のビューを自動で継承し、24件に合格した。この別名は実験で追加した。 [発行と拒否の記録](../measurements/cjson-sort-release.json)

Rust・C++ の対照では、公開する名前と適用する比較規則を一つの表にまとめ、関数と検査対象を生成した。候補の呼び先だけを変えた場合も、期待値は同じ承認表から取得した。Mizume と同じ観測器で、誤った委譲と1.5.0、1.7.8の不一致を検出し、1.7.9と別名追加の正常版を発行した。新しい比較規則の選択は三方式とも明示が必要だった。既存仕様を保つ別名では、Mizume は構造からビューを継承し、対照は当該規則を表の一項目で再利用できた。ここで確認した差は登録の有無で、移行・保守の総費用は今後の比較対象とする。 [比較コード](../../benchmarks/compatibility/cjson_sort_release.py)

## 再現

Clang、ar、Rust、Git、Python 3.11以降を使う。参照先の四つのタグのソースアーカイブを取得し、`cjson-1.4.7.tar.gz`、`cjson-1.5.0.tar.gz`、`cjson-1.7.8.tar.gz`、`cjson-1.7.9.tar.gz` として同じディレクトリに保存する。スクリプトは SHA-256 を照合して一時ディレクトリでビルドする。実測環境は macOS arm64。 [1.4.7](https://codeload.github.com/DaveGamble/cJSON/tar.gz/v1.4.7)・[1.5.0](https://codeload.github.com/DaveGamble/cJSON/tar.gz/v1.5.0)・[1.7.8](https://codeload.github.com/DaveGamble/cJSON/tar.gz/v1.7.8)・[1.7.9](https://codeload.github.com/DaveGamble/cJSON/tar.gz/v1.7.9)

```sh
cargo build --release --locked
MIZUME_NATIVE_TIMEOUT_MS=8000 python3 -m benchmarks.compatibility.cjson_sort_release /path/to/cjson-archives
```
