# ネイティブ試験の期限とホストの遅延

Mizume のネイティブ試験は実時間の上限を 2 秒にしている。別の検証やビルドとの同時実行で LZ4 の一部が期限に達し、単独の再試行は発行まで合格した。期限に達したときの旧例はレビューで未確認となる。 [LZ4 の発行試験](LZ4_COMPATIBILITY.md#再現)・[検証プロトコル](../PROTOCOL.md#公開関数の戻り値を保存する)

macOS arm64 で、小さな C プログラムを子プロセスとして実行した。約 0.12 CPU 秒で終了する子、その子を OS の停止シグナルで 2.75 秒止めた場合、継続的に CPU を使う子、シグナルを待ち続ける子をそれぞれ 3 回試した。専用の子の実行時間と CPU 時間は `wait4` で取得した。強制停止は同じ処理に対する実時間の遅れを制御するために使った。実際のビルド負荷の頻度を測る試験ではない。 [試行ごとの記録](../measurements/native-deadline-trials.json)・[Apple の wait4](https://developer.apple.com/library/archive/documentation/System/Conceptual/ManPages_iPhoneOS/man2/waitpid.2.html)

| 子の動作 | 実時間 2 秒 | 実時間 4 秒 | 実時間 4 秒と CPU 2 秒 |
| --- | --- | --- | --- |
| 短い処理 | 合格、0.131 秒 | 合格、0.125 秒 | 合格、0.125 秒 |
| 停止後に同じ短い処理 | 期限切れ、2.002 秒 | 合格、2.883 秒 | 合格、2.883 秒 |
| CPU を使い続ける | 期限切れ、2.001 秒 | 期限切れ、4.001 秒 | CPU 上限、2.007 秒 |
| 入力を待ち続ける | 期限切れ、2.002 秒 | 期限切れ、4.001 秒 | 期限切れ、4.002 秒 |

時間は終了までの中央値。実時間 2 秒のとき、停止した有限処理と待ち続けた処理は、どちらも CPU 時間の中央値が 3 ミリ秒未満だった。CPU 時間を追加してもこの二つは期限時点で区別できない。CPU 上限と実時間の上限を併用すれば、負荷で遅れた有限処理に余裕を与えながら、CPU を占有する場合を早く中断できる。長い実時間上限には、CPU をほとんど使わない停止の検出を遅らせる費用がある。外部依存を含む試験を自動で繰り返すと、同じ外部効果が繰り返される場合もある。 [Apple の CPU 資源上限](https://developer.apple.com/library/archive/documentation/System/Conceptual/ManPages_iPhoneOS/man2/setrlimit.2.html)

## 実際の C コンパイルが同時に走る場合

Apple arm64 の論理 CPU 8 個の環境で、固定した Zstandard 1.5.7 の実装を使った。子は 8 MiB の同じ入力を圧縮・展開し、全バイトの一致を 125 回または 800 回検証する。各条件を4回実行した。負荷条件では、Zstandard の実際の翻訳単位を Clang で並行にコンパイルする8個のワーカーを走らせた。負荷ありの各ブロックで100〜107個のオブジェクトを生成した。 [個別の実測値](../measurements/native-ci-pressure.json)・[固定した Zstandard の公開宣言](https://github.com/facebook/zstd/blob/f8745da6ff1ad1e7bab384bd1f9d742439278e99/lib/zstd.h)

| 800 回の照合 | 単独で合格 | 8 個の並行ビルド中に合格 | 並行時の終了までの中央値 |
| --- | ---: | ---: | ---: |
| 実時間 2 秒 | 4/4 | 0/4 | 2.004 秒で実時間の上限 |
| 実時間 4 秒 | 4/4 | 4/4 | 3.313 秒で完了 |
| 実時間 4 秒と CPU 2 秒 | 4/4 | 0/4 | 2.623 秒で CPU の上限 |

125 回の処理は全条件で通った。同じライブラリ関数を呼ぶ SPG を用意し、既定の Mizume の `verify` も実行した。800 回は単独で 4/4、並行ビルド中に 0/4 で、後者はすべて `timed_out` だった。125 回は双方で4/4だった。Mizume の呼び出し時間には検証用バイナリの生成も含まれる。

800 回を完了した子の CPU 時間は、実時間 4 秒の条件で単独時に中央値 1.291 秒、並行時に 2.655 秒だった。CPU 時間の上限も、この環境では有限で正しい処理を止めた。

### Mizume の検証で実時間の上限を指定する

運用側が `MIZUME_NATIVE_TIMEOUT_MS` を指定して、同じ SPG のネイティブ検証を再実行できる。標準の実時間上限は2秒。設定値は検証プロセスが使い、Z3 はソルバー用の期限に従う。 [実行例の検証](../PROTOCOL.md)

負荷下で800回を検査する同じ `verify` を使い、2秒では二つのブロックで合わせて0/7、4秒では最初のブロックで0/4、次のブロックで3/3、8秒では3/3が合格した。単独実行は各設定ですべて合格した。4秒の成否はブロック間で変わった。8秒の結果はこの負荷とホストでの観測であり、用途に応じた既定値の判断には複数の環境での比較が残る。 [Mizume の検証記録](../measurements/native-timeout-override.json)

```sh
python3 -m benchmarks.native.native_deadline_trials --repetitions 3
python3 -m benchmarks.native.native_ci_pressure /path/to/zstd --jobs 8 --repetitions 4
python3 -m benchmarks.native.native_ci_pressure /path/to/zstd --jobs 8 --repetitions 3 \
  --mizume-timeout-ms 4000 8000
```

## 検査が起動した子プロセスも停止する

発行時に実行する外部試験から子を起動し、500 ms の期限を超えて停止させた。以前の処理系では発行を拒否した後も子が動き、1.25秒の待機後に印を残した。更新版は親子が属するプロセスグループを止め、元の SPG を保持し、印も残らなかった。発行を受理する通常の子プロセス付き試験も合格した。確認したホストは macOS arm64。 [期限と発行の回帰試験](../../benchmarks/migration/test_release_probe.py)
