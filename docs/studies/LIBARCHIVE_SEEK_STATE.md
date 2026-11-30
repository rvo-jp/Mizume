# libarchive のシーク可否確認と読み取り状態
<!-- authority: unknown -->

libarchive 3.8.8 では、シークをサポートしない形式で `archive_seek_data` を呼ぶと、エラーを返し、同じハンドルを以降の読み取りに使えなくした。VLC のテーマ読み込みで報告され、3.8.9 で修正された。調べる対象は、問い合わせの戻り値が同じでも後続の公開操作が変わる場合に、何を根拠に再検証を選べるか。 [VLC 3.0.23 の実装](https://github.com/videolan/vlc/blob/3.0.23/modules/stream_extractor/archive.c)・[上流の報告](https://github.com/libarchive/libarchive/issues/3323)・[修正と追加テスト](https://github.com/libarchive/libarchive/pull/3325)・[3.8.9 の公開履歴](https://github.com/libarchive/libarchive/releases/tag/v3.8.9)

## 実測

公式のソース配布物からビルドした動的ライブラリを使った。標準ライブラリで生成した二エントリの ustar と ZIP をメモリから開き、ZIP はストリーム用の読み取りを明示した。最初のヘッダーの後に `archive_seek_data(a, 0, SEEK_CUR)` を一回加えるか、直接続けるかを比較した。後続操作ごとにハンドルを作り直し、バイト列、ブロックの位置と内容、ファイル記述子への出力、スキップ後の次エントリ、直接進んだ次エントリの内容を照合した。

| libarchive | シーク可否確認の戻り値 | 確認を挟まない読み取り | 確認後の読み取り |
| --- | --- | --- | --- |
| 3.8.7 | `ARCHIVE_FATAL` | 10/10 成功 | 10/10 成功 |
| 3.8.8 | `ARCHIVE_FATAL` | 10/10 成功 | 0/10 成功 |
| 3.8.9 | `ARCHIVE_FAILED` | 10/10 成功 | 10/10 成功 |

3.8.8 では確認後の5操作すべてが両形式で `ARCHIVE_FATAL` を返した。確認操作の戻り値だけを基準版と照合した場合、3.8.7 から 3.8.8 への回帰を見逃す。3.8.9 の復旧では、以降の読み取りの維持と、確認操作の戻り値の改訂を併せて扱う必要がある。

3.8.8 の `archive_seek_data` から観測した5入口へ直接呼び出す箇所はない。変更はハンドル内部の状態フィールドへの書き込みで、ブロック取得、スキップ、次ヘッダーが参照する状態判定に伝わる。バイト取得とファイル記述子への出力はブロック取得を利用する。呼び出し元を辿るだけの選定に、状態を共有する操作の探索を加える根拠になる。C/C++ では同じフィールドへの依存を解析できるため、比較にはその解析や既存テストを利用できる対照が必要になる。 [3.8.8 の読み取り実装](https://github.com/libarchive/libarchive/blob/v3.8.8/libarchive/archive_read.c)・[記述子への出力](https://github.com/libarchive/libarchive/blob/v3.8.8/libarchive/archive_read_data_into_fd.c)

両版の上流ライブラリテストも実行した。3.8.8 は746件合格、50件スキップ、1件失敗。3.8.9 は796件合格、50件スキップ、1件失敗。両版の失敗はディスク上の特殊な許可ビットを確認する `test_write_disk_perms` だった。3.8.9 で追加された ustar と RAR5 の非対応シーク試験はともに合格した。 [追加した検査の詳細](https://github.com/libarchive/libarchive/pull/3325)

## 得られたことと次の比較

この試験では、同じハンドルで実行できる5つの観測を選び、シーク可否確認を各観測に一括して前置した。操作の選定と、その失敗後も読み取れるという規則には人の判断を使った。3.8.9 の上流テストも同種の回帰を ustar と RAR5 で検出する。従来の CI でも同じ合成と検出を行える。次に費用差を測るなら、既存のテストから使える操作・形式・保持条件をどれだけ取り出せるか、後続版で追加した入口の検査にどれだけ判断を要するかを測る。この時点の試験はネイティブライブラリの観測と既存テストの比較までで、Kernel による対象の導出や、エージェントによる保守費用は未計測。

## 後続操作の選定と失敗理由の区別

公式三版のビルド設定を Clang に渡し、`archive_seek_data` に増減したフィールド書き込みを AST から取得した。3.8.8 は、形式にシーク操作がないときと、シーク操作自体が `ARCHIVE_FATAL` を返したときの二箇所で `archive.state` を更新する。3.8.9 は、形式に操作がないときの更新だけを取り除く。 [3.8.8 の読み取り実装](https://github.com/libarchive/libarchive/blob/v3.8.8/libarchive/archive_read.c)・[3.8.9 の公開ヘッダー](https://github.com/libarchive/libarchive/blob/v3.8.9/libarchive/archive.h)

以前の5観測に、呼び出し側が領域を用意する `archive_read_next_header2` と、形式を答える `archive_format` を追加した。変更フィールドを読む関数を直接呼び出しだけで辿ると、7観測中2観測が対象になった。読取りハンドルの生成時に登録する関数表の接続も辿ると、読み取りに関わる6観測すべてが対象になり、`archive_format` は対象外だった。追加したヘッダー読み取りも、回帰版ではシーク確認後に失敗し、修正版で回復した。観測操作と合法な開始状態は事前に用意した。選定はこの読取りハンドルとビルド構成に限る。 [各版の選定経路と実測](../measurements/libarchive/seek-contract/results.json)

「この形式はシークできないが、確認後も読み取りを続けられる」という条件を、同じ候補版で確認操作を挟む場合と挟まない場合の差で調べた。候補版の通常の読み取りが基準版と一致することも独立して確認した。

| libarchive | 確認後も読み取りが可能 | 確認のコードまで旧版と同じ | RAR の読取り元が失敗した後も読み取りが可能 |
| --- | ---: | ---: | --- |
| 3.8.7 | 12/12 | 12/12 | 可 |
| 3.8.8 | 0/12 | 0/12 | 不可 |
| 3.8.9 | 12/12 | 0/12 | 不可 |

RAR は上流の正常な試験アーカイブを使った。利用側のシーク用コールバックを成功させる対照では、三版ともシーク結果が0で、その後の内容が一致した。コールバックが実際の失敗を表す `ARCHIVE_FATAL` を返した場合、3.8.9 は後続読み取りにも `ARCHIVE_FATAL` を返した。形式非対応と読み取り元の失敗を「負の結果」の一種類として扱うと、後者まで継続を要求してしまう。保持する方針には、失敗の理由と、後続操作に必要な状態を含める。 [コールバックの公開契約](https://github.com/libarchive/libarchive/blob/v3.8.9/libarchive/archive.h#L274-L279)・[正常な RAR 観測の上流試験](https://github.com/libarchive/libarchive/blob/v3.8.9/libarchive/test/test_read_format_rar.c)

この選定は既存の C 実装と登録済み観測から実行できた。Mizume で検証すべき追加の効果は、読み取り元や形式の契約を一度記録し、公開入口の追加・改訂の後にも、正しい失敗理由と観測を対応させる費用が減るかどうか。外部依存の実際の状態遷移を、C の型だけから確定することはできない。

## 再現

各公式リリースの `libarchive-<version>.tar.gz` を展開する。ソース配布物の SHA-256 は次のとおり。 [3.8.7](https://github.com/libarchive/libarchive/releases/tag/v3.8.7)・[3.8.8](https://github.com/libarchive/libarchive/releases/tag/v3.8.8)・[3.8.9](https://github.com/libarchive/libarchive/releases/tag/v3.8.9)

| 版 | SHA-256 |
| --- | --- |
| 3.8.7 | `4b787cca6697a95c7725e45293c973c208cbdc71ae2279f30ef09f52472b9166` |
| 3.8.8 | `038918ea315cdd446cc63acfe880d6011832bbe1711c887de5de5441b306c190` |
| 3.8.9 | `f5a6539059cf5e597dbeda37bfa4874b1e8dea063c8d93bf85a2b44af90a5bd4` |

macOS 26.6.2 arm64、Apple Clang 21.0.0、CMake 3.28.3、Python 3.13.5 で計測した。以下はソースを展開したディレクトリで実行する。3.8.7 の配布物は CMake のテスト一覧に欠落ファイルがあったため、動的ライブラリのみビルドした。

```sh
for version in 3.8.7 3.8.8 3.8.9; do
    tests=ON
    if [ "$version" = 3.8.7 ]; then tests=OFF; fi
    cmake -S "libarchive-$version" -B "build-$version" \
        -DCMAKE_BUILD_TYPE=Release -DCMAKE_EXPORT_COMPILE_COMMANDS=ON \
        -DENABLE_TEST="$tests"
    cmake --build "build-$version" --target archive
    if [ "$tests" = ON ]; then
        cmake --build "build-$version" --target libarchive_test
    fi
done

python3 /path/to/mizume/benchmarks/compatibility/libarchive_seek_history.py \
    build-3.8.7/libarchive/libarchive.dylib \
    build-3.8.8/libarchive/libarchive.dylib \
    build-3.8.9/libarchive/libarchive.dylib

ctest --test-dir build-3.8.8 -R '^libarchive_test_' --output-on-failure
ctest --test-dir build-3.8.9 -R '^libarchive_test_' --output-on-failure
```

後続操作の選定は Mizume リポジトリから実行する。公開三版のソースとビルドを含むディレクトリを指定する。Clang で生成した `compile_commands.json` と `libarchive.dylib` を使う。

```sh
python3 -m benchmarks.compatibility.libarchive.seek_contract /path/to/build-parent
```
