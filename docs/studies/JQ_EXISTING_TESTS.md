# jq の既存テストを発行条件に使う
<!-- authority: unknown -->

jq 1.8 系は、文字列に対する `index`、`rindex`、`indices` が返す位置を、バイト単位から Unicode コードポイント単位に変更した。位置を文字列のスライスへ渡すと、同じ入力でも取り出す文字列が変わる。実際の変更に伴い、公開テストに追加された条件を使って発行の判定と準備作業を比較した。 [上流の変更](https://github.com/jqlang/jq/pull/3065)

## 公式テストをそのまま実行した結果

jq 1.7.1 と 1.8.1 の `tests/jq.test` から、三関数のいずれかを呼ぶテストを同じ規則で抽出した。空行区切りのテストを読み、プログラム・入力・期待出力を上流ファイルから取得した。1.7.1 の8件はそのまま残り、1.8.1 では多バイト文字を含む4件が加わった。抽出した行を両版の公式 macOS arm64 バイナリへ `--run-tests` で渡した。 [1.7.1 のテスト](https://github.com/jqlang/jq/blob/jq-1.7.1/tests/jq.test)・[1.8.1 のテスト](https://github.com/jqlang/jq/blob/jq-1.8.1/tests/jq.test)

| 実行する jq | 1.7.1 由来の条件 | 1.8.1 由来の条件 |
| --- | ---: | ---: |
| 1.7.1 | 8/8 | 8/12 |
| 1.8.1 | 8/8 | 12/12 |

たとえば、新版のテストにある文字列の切り出しは1.7.1で「正xy」、1.8.1で「正」になった。検索の期待値が変わった4件を、依存を更新する際に製品の要件として採用するかは発行担当が決める。この試験では、既存の8件を保ち、追加4件を受け入れる方針を比較した。既存の利用側が旧来の位置を要求している場合は、その要求も独立に確認する必要がある。 [追加された条件の結果](../measurements/jq-existing-tests.json)

## 共有ライブラリの発行で比較する

同じ二版の `libjq` をビルドし、三方式の共有ライブラリから同じ C アダプターを使って呼んだ。既存のテストから入力と結果を機械的に取り込み、期待値の手入力は0件だった。Mizume の観測器は、対象となる JSON の整数、文字列、null、配列を正規化し、出力ごとにバイト長と8バイトずつの値を報告する。これにより配列の構造や複数出力の順番も照合できる。Rust・C++ の対照は同じアダプターを実行し、解析した JSON を上流の期待値と比較した。

Mizume は8件を承認して1.7.1を発行した。1.8.1への更新は8件を維持した。追加4件を指定すると1.7.1は拒否され、1.8.1は12件を通過して発行された。追加条件を Git に保存した後、1.7.1への切り戻しも拒否した。Rust・C++ の対照は同じ入力と期待値で一致する判定を得て、合格した候補の検査済みバイナリを発行した。 [発行の実測](../measurements/jq-existing-tests.json)

CLI の検査では、公式の実行器が元のテスト形式を直接読めた。共有ライブラリの検査では三方式に共通の C アダプターが必要だった。Mizume は既存の発行条件に追加分を組み合わせ、旧条件との照合を処理系に任せられた。対象のテストを選ぶ作業と、変更後の位置を製品の契約として採用する判断は残った。この範囲では、既存テストの取り込みを理由に反復エージェント比較へ進む根拠は得られていない。 [採用を判断する比較の開始条件](../EVALUATION.md#反復比較を開始する条件)

## 再現

macOS arm64、Python 3.11以降、Clang、Rust、Git、make を使う。次のリリースからソースの `jq-1.7.1.tar.gz` と `jq-1.8.1.tar.gz`、macOS arm64 バイナリを同じディレクトリへ取得する。バイナリをそれぞれ `jq-1.7.1`、`jq-1.8.1` と命名して実行権限を与える。スクリプトは四ファイルの SHA-256 を照合してから一時ディレクトリで実行する。対象のテストは正規表現を使わないため、ソースビルドでは Oniguruma を外した。 [jq 1.7.1](https://github.com/jqlang/jq/releases/tag/jq-1.7.1)・[jq 1.8.1](https://github.com/jqlang/jq/releases/tag/jq-1.8.1)

```sh
cargo build --release --locked
MIZUME_NATIVE_TIMEOUT_MS=8000 python3 -m benchmarks.compatibility.jq_existing_tests /path/to/jq-artifacts
```

## 利用側の既存 CI が配布を止めた事例

Debian の `python-jq` では、システムの libjq を 1.8.0 に更新すると、既存テストが二つ失敗した。公開入口 `jq.compile` と `jq.jq` はどちらも不正な入力 `!` で `ValueError` を送出した。二つの試験が比べていた診断文には、新版で列番号、入力位置を指す記号などが加わっていた。Debian の移行判定は、利用側のテストを実行して、この組み合わせを止めた。jq.py の修正は二つの試験で新版の診断文を許容し、旧版の診断文も残した。 [Debian の障害報告と修正](https://bugs.debian.org/1107782)・[jq.py の実際の変更](https://github.com/mwilliamson/jq.py/commit/b30a191c197a70df22b9b564c910eeb96031c065)

同じ二版の libjq と、jq.py の修正前後のコミットを macOS arm64 で組み合わせた。各組の共有拡張を空の作業ディレクトリでビルドし、既存テストをすべて実行した。

| 既存の jq.py テスト | libjq 1.7.1 | libjq 1.8.0 |
| --- | ---: | ---: |
| 修正前 | 66/66 | 64/66 |
| 修正後 | 66/66 | 66/66 |

Debian の報告は65件、今回の jq.py 上流コミットでは66件を実行した。失敗した二件は一致した。両入口を直接呼ぶと、組み込んだ libjq が同じなら jq.py の修正前後で診断文も一致した。修正後も両入口が `ValueError` を送出し、新旧の実際の文面を受理した。 [全組み合わせの結果](../measurements/jq-consumer-tests.json)

診断を観測に取り込む形式には、文面が契約に含まれるかの判断が必要になる。例外の型だけで照合すれば、今回の文面変更は通る。既存の利用側が全文や特定の位置情報を必要としている場合は、型の確認だけでは要件の逸脱を検出できない。逆に旧文面だけを固定すれば、今回のように新しい文面を受け入れる改訂を明示しなければ配布は止まる。実際の修正で必要だった判断は、新版の文面を両入口に許すことだった。対象の二入口は、既存 CI の失敗箇所に出ていた。この事例では、検出や対象の特定を専用の発行機構に移しても大きな手間を省ける根拠がない。既存 CI でも特定しにくい、複数境界の対応付けや方針の反復適用を調べる。

### 利用側テストの再現

macOS arm64、Python 3.13、Clang、make を使う。下記二つのアーカイブを同じディレクトリへ取得する。同梱の libjq を静的にビルドし、jq.py のシステムライブラリを利用する設定で各組を照合する。既存テストや拡張の実装へのパッチは不要。

- `jqpy-old.tar.gz` [旧版のコミット](https://codeload.github.com/mwilliamson/jq.py/tar.gz/de2b40341bd616a355d1be31e515ba30fecb0d7e)
- `jqpy-updated.tar.gz` [修正版のコミット](https://codeload.github.com/mwilliamson/jq.py/tar.gz/b30a191c197a70df22b9b564c910eeb96031c065)

```sh
python3 -m venv /tmp/mizume-jqpy-venv
/tmp/mizume-jqpy-venv/bin/python -m pip install 'Cython==3.1.1' 'pytest==8.3.5' 'setuptools==80.9.0'
/tmp/mizume-jqpy-venv/bin/python -m benchmarks.compatibility.jq_consumer_tests /path/to/jqpy-archives
```
