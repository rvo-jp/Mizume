# ネイティブ試験の期限とホストの遅延

Coctra のネイティブ試験は実時間の上限を 2 秒にしている。別の検証やビルドとの同時実行で LZ4 の一部が期限に達し、単独の再試行は発行まで合格した。期限に達したときの旧例はレビューで未確認となる。 [LZ4 の発行試験](LZ4_COMPATIBILITY.md#再現)・[検証プロトコル](../PROTOCOL.md#公開関数の戻り値を保存する)

macOS arm64 で、小さな C プログラムを子プロセスとして実行した。約 0.12 CPU 秒で終了する子、その子を OS の停止シグナルで 2.75 秒止めた場合、継続的に CPU を使う子、シグナルを待ち続ける子をそれぞれ 3 回試した。専用の子の実行時間と CPU 時間は `wait4` で取得した。強制停止は同じ処理に対する実時間の遅れを制御するために使った。実際のビルド負荷の頻度を測る試験ではない。 [試行ごとの記録](../measurements/native-deadline-trials.json)・[Apple の wait4](https://developer.apple.com/library/archive/documentation/System/Conceptual/ManPages_iPhoneOS/man2/waitpid.2.html)

| 子の動作 | 実時間 2 秒 | 実時間 4 秒 | 実時間 4 秒と CPU 2 秒 |
| --- | --- | --- | --- |
| 短い処理 | 合格、0.131 秒 | 合格、0.125 秒 | 合格、0.125 秒 |
| 停止後に同じ短い処理 | 期限切れ、2.002 秒 | 合格、2.883 秒 | 合格、2.883 秒 |
| CPU を使い続ける | 期限切れ、2.001 秒 | 期限切れ、4.001 秒 | CPU 上限、2.007 秒 |
| 入力を待ち続ける | 期限切れ、2.002 秒 | 期限切れ、4.001 秒 | 期限切れ、4.002 秒 |

時間は終了までの中央値。実時間 2 秒のとき、停止した有限処理と待ち続けた処理は、どちらも CPU 時間の中央値が 3 ミリ秒未満だった。CPU 時間を追加してもこの二つは期限時点で区別できない。CPU 上限と実時間の上限を併用すれば、負荷で遅れた有限処理に余裕を与えながら、CPU を占有する場合を早く中断できる。長い実時間上限には、CPU をほとんど使わない停止の検出を遅らせる費用がある。外部依存を含む試験を自動で繰り返すと、同じ外部効果が繰り返される場合もある。 [Apple の CPU 資源上限](https://developer.apple.com/library/archive/documentation/System/Conceptual/ManPages_iPhoneOS/man2/setrlimit.2.html)

Coctra の既定値は維持した。次の判定には、実際の継続統合の負荷で起きる未確認件数と、追加の待ち時間を同じ試験で測る必要がある。

```sh
python3 benchmarks/native_deadline_trials.py --repetitions 3
```
