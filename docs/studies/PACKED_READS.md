# 固定幅の入力をまとめて検査する
<!-- authority: agent -->

衛星画像の分類では、長さを確認済みの入力でも、生成されたコードが画素ごとに範囲を確認していた。C++対照でベクトル化を切ると処理時間の差が縮まり、Mizumeの生成IRで入力の境界分岐だけを取り除く対照ではLLVMが自動ベクトル化した。そこで、プログラムがループの前で検証した入力長と反復数を、コード生成時の証明に使った。 [衛星画像の発行条件](RASTER_PUBLICATION.md)・[LLVMのベクトル化](https://llvm.org/docs/Vectorizers.html)

`view_word` は2・4バイトとLE・BEを扱う。一つの読取りで必要な幅が不足すると、メモリを読まずに指定値を返す。ループの真側で、あるビューの長さが `count * stride` と一致し、積が折り返さないと分かると、その範囲の `i * stride + lane` から、要素内に収まる読取りを証明できる。LLVM側では必要に応じてビューの重複を実行時に検査する。 [読取りと最適化の仕様](../DESIGN.md#借りたバイト列の操作)・[LLVMのポインタ検査](https://llvm.org/docs/Vectorizers.html#runtime-checks-of-pointers)

## 実画像と音声での比較

Apple M1、Apple Clang 21の `-O2` で、同じC ABIを持つ共有ライブラリを比較した。CPU時間は入力がメモリにある状態で、実行順を交替した試行の中央値。分類器は各試行後に全画素を照合した。音声はNASAの二音源の全体と、2048フレームごとに分けた3,238区間のピークを独立計算と照合した。 [入力と各試行](../measurements/packed-reads/results.json)・[走行音](https://science.nasa.gov/resource/sounds-of-perseverance-mars-rover-driving-sol-16-90-second-highlights/)・[飛行中音声](https://science.nasa.gov/resource/in-flight-perseverance-rovers-interplanetary-sound/)

| 入力 | 個別に検査 | 固定幅を導入し個別に検査 | まとめて証明 | C++ `-O2` | C++の別表現で最速 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 衛星画像、7月9日（ns/画素） | 4.58 | 4.44 | 0.38 | 0.76 | 0.73 |
| 衛星画像、7月12日（ns/画素） | 4.53 | 4.38 | 0.38 | 0.76 | 0.73 |
| 走行音（ns/フレーム） | — | 2.58 | 0.39 | 0.64 | 0.28 |
| 飛行中音声（ns/フレーム） | — | 2.58 | 0.40 | 0.64 | 0.29 |

16ビット読取りへの置換だけでは分類器の速度はほぼ変わらなかった。範囲証明を加えたコードには、Clangが幅16のベクトルループを生成した。音声では、符号付きサンプルを表す式に替えた別試行で0.16〜0.19 ns/フレームだった。同じ試行に含めたC++の符号付き読取りは0.29〜0.36 ns/フレーム。生成コードの形と式の選択で結果が変わるため、速度の比較はここで測ったカーネルの範囲に限る。 [測定の再現](https://github.com/rvo-jp/Mizume/tree/ab42879f/benchmarks/files/raster_publication)・[音声対照の実装](https://github.com/rvo-jp/Mizume/tree/dcb9c2e6/benchmarks/files)

## 保証と導入範囲

保護ページの直前に置いた入力、空と端数の範囲、変更された終端や添字、ビューの取り違え、整数の折返し、要素の境界をまたぐ読取り、重複する入出力をCの実行試験で確認した。IRの試験は、同じストライドで要素内と要素外の読取りを比較し、省く境界条件と残す条件を区別する。PNGでは読み取りヘルパーの置換も試した。既存アプリの56入力では出力が一致したが、公開モジュールに短いビューと `complete=true` を渡す組合せで従来と異なるため、その置換は見送った。 [Cの試験](../../benchmarks/native/test_byte_view.py)・[IRの試験](../../src/lower/tests.rs)

WAVEのCLIは、フレームを分解する研究用の分類器から、符号付き16ビットサンプルの最大値を取る小さな共通モジュールへ構成を簡素化した。既存のWAVE走査にピーク計測を加え、音声の断片を借り期間内に処理する。チャンネル数はWAVEの形式条件で確認する。サンプル単位の集計なので、断片がフレームの途中で終わる3チャンネルの入力でも処理できる。 [PCMの利用条件](../../stdlib/README.md#pcm)・[ネイティブCLI](../../apps/wav-layout/README.md)
